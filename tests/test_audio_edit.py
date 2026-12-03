"""Unit, archive, API, confinement, stale-race, and real-FFmpeg synthetic tests for non-destructive Audio Edit."""

import copy
import hashlib
import importlib
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

import archive
import fetch
import project as store

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
ROOT = store.ROOT


def _load_editor_api(models_dir, output_dir):
    """Import the real editor_api module in an isolated package namespace with stubbed ComfyUI globals."""
    pkg_name = "_h3_audio_edit_test_pkg"

    folder_paths = types.ModuleType("folder_paths")
    folder_paths.models_dir = str(models_dir)
    folder_paths.folder_names_and_paths = {}
    folder_paths.filename_list_cache = {}
    folder_paths.get_output_directory = lambda: str(output_dir)
    folder_paths.get_input_directory = lambda: str(output_dir)
    folder_paths.get_user_directory = lambda: str(output_dir)
    folder_paths.get_folder_paths = lambda kind: [os.path.join(str(models_dir), kind)]
    folder_paths.get_filename_list = lambda kind: []

    comfy_nodes = types.ModuleType("nodes")
    comfy_nodes.NODE_CLASS_MAPPINGS = {}

    server = types.ModuleType("server")
    server.PromptServer = types.SimpleNamespace(
        instance=types.SimpleNamespace(send_sync=lambda *args, **kwargs: None)
    )

    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(REPO_ROOT)]
    patched = {
        "folder_paths": folder_paths,
        "nodes": comfy_nodes,
        "server": server,
        pkg_name: pkg,
        f"{pkg_name}.fetch": fetch,
        f"{pkg_name}.project": store,
    }
    for sub in ("archive", "cuts", "listen", "lips", "scene", "detail", "media", "vosr2", "looks", "patches", "policy",
                "hold_cache", "hybrid"):
        patched[f"{pkg_name}.{sub}"] = importlib.import_module(sub)

    with mock.patch.dict(sys.modules, patched):
        spec = importlib.util.spec_from_file_location(f"{pkg_name}.editor_api", REPO_ROOT / "editor_api.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[f"{pkg_name}.editor_api"] = mod
        spec.loader.exec_module(mod)
    return mod, folder_paths, comfy_nodes, server


class _FakeRequest:
    def __init__(self, name, body=None):
        self.match_info = {"name": name}
        self._body = body

    async def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _decode_pcm(path, rate=48000):
    raw = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(rate), "-f", "f32le", "-",
    ])
    return np.frombuffer(raw, dtype=np.float32)


def _region_rms_and_freq(pcm, start_sec, end_sec, rate=48000):
    a = int(round(start_sec * rate))
    b = int(round(end_sec * rate))
    seg = pcm[a:b]
    rms = float(np.sqrt(np.mean(seg ** 2))) if len(seg) else 0.0
    if len(seg) < 64 or rms < 1e-4:
        return rms, 0.0
    windowed = seg * np.hanning(len(seg))
    spec = np.abs(np.fft.rfft(windowed))
    freqs = np.fft.rfftfreq(len(windowed), 1.0 / rate)
    return rms, float(freqs[int(np.argmax(spec))])


def _decode_rgb_frames(path, width, height):
    raw = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", path, "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ])
    frame_bytes = width * height * 3
    count = len(raw) // frame_bytes
    return np.frombuffer(raw[:count * frame_bytes], dtype=np.uint8).reshape((count, height, width, 3))


def _frame_hashes(path, width, height):
    frames = _decode_rgb_frames(path, width, height)
    return [hashlib.sha256(frame.tobytes()).hexdigest() for frame in frames]


def _audio_stream_meta(path):
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=sample_rate,channels,codec_name", "-of", "json", path,
    ], text=True)
    streams = json.loads(out).get("streams") or []
    return streams[0] if streams else None


class AudioEditDomainTest(unittest.TestCase):
    def _sample_project(self, kind="footage", quality="footage"):
        source = {
            "id": "t_orig",
            "file": "c1_t_orig.mp4",
            "subfolder": f"{ROOT}/demo/clips",
            "poster": "c1_t_orig.jpg",
            "frames": 72,
            "quality": quality,
            "seed": None if kind == "footage" else 42,
            "size": [320, 180],
            "source": "interview.mp4" if kind == "footage" else None,
        }
        clip = {
            "id": "c1",
            "name": "Interview" if kind == "footage" else "Shot 1",
            "action": "" if kind == "footage" else "A speaker talks.",
            "seconds": 3,
            "takes": [source],
            "active": "t_orig",
        }
        if kind == "footage":
            clip["kind"] = "footage"
        proj = store.new_project("Demo")
        proj["clips"] = [clip]
        proj["timeline"] = [{"id": "i1", "clip": "c1", "start": 0, "in": 6, "out": 66}]
        return proj, clip, source

    def test_clean_audio_edit_normalizes_full_and_partial_ranges_and_rejects_invalid_inputs(self):
        _, clip, source = self._sample_project()
        asset = {"file": "line.wav", "subfolder": f"{ROOT}/demo/assets"}

        # Omitted in/out defaults to full clip
        got_source, info = store.clean_audio_edit(clip, {"take": "t_orig", "mode": "replace", "audio": asset, "name": "dir/voice.wav"})
        self.assertIs(got_source, source)
        self.assertEqual((info["in"], info["out"], info["frames"]), (0, 72, 72))
        self.assertEqual(info["name"], "voice.wav")

        # Partial range mute
        _, mute_info = store.clean_audio_edit(clip, {"take": "t_orig", "mode": "mute", "in": 12, "out": 36})
        self.assertEqual((mute_info["mode"], mute_info["in"], mute_info["out"]), ("mute", 12, 36))
        self.assertNotIn("audio", mute_info)

        # Validation failures
        bad_payloads = [
            "not-a-dict",
            {"take": "missing", "mode": "mute"},
            {"take": "t_orig", "mode": "dub"},
            {"take": "t_orig", "mode": "mute", "in": 20, "out": 20},
            {"take": "t_orig", "mode": "mute", "in": 30, "out": 20},
            {"take": "t_orig", "mode": "mute", "in": -1, "out": 10},
            {"take": "t_orig", "mode": "mute", "in": 0, "out": 73},
            {"take": "t_orig", "mode": "mute", "in": True, "out": 10},
            {"take": "t_orig", "mode": "mute", "in": 0, "out": None},
            {"take": "t_orig", "mode": "mute", "audio": asset},
            {"take": "t_orig", "mode": "replace"},
            {"take": "t_orig", "mode": "replace", "audio": {"file": "pic.png", "subfolder": f"{ROOT}/demo/assets"}},
            {"take": "t_orig", "mode": "replace", "audio": {"file": "../escape.wav", "subfolder": f"{ROOT}/demo/assets"}},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                store.clean_audio_edit(clip, payload)

    def test_attach_keeps_active_take_timeline_and_quality_status_and_works_with_take_management(self):
        for kind, quality in (("footage", "footage"), ("generated", "draft"), ("generated", "final")):
            with self.subTest(kind=kind, quality=quality):
                proj, clip, source = self._sample_project(kind=kind, quality=quality)
                timeline_before = copy.deepcopy(proj["timeline"])
                _, edit = store.clean_audio_edit(clip, {
                    "take": "t_orig", "mode": "replace", "in": 12, "out": 48,
                    "audio": {"file": "new_line.wav", "subfolder": f"{ROOT}/demo/assets"},
                    "name": "new_line.wav",
                })
                new_take = store.build_audio_edit_take(
                    source, "t_aud", "c1_t_aud.mp4", f"{ROOT}/demo/clips",
                    {"poster": "c1_t_aud.jpg", "frames": 72, "size": [320, 180]}, edit,
                )
                store.attach_audio_edit_take(proj, "c1", "t_orig", new_take, expected_source=source)

                # Non-destructive: original cut selection and timeline unchanged
                self.assertEqual(clip["active"], "t_orig")
                self.assertEqual(proj["timeline"], timeline_before)
                self.assertEqual([t["id"] for t in clip["takes"]], ["t_orig", "t_aud"])
                self.assertNotIn("edit", new_take)
                self.assertEqual(new_take["quality"], quality)
                self.assertEqual(store.take_range_status(new_take, 6, 66), quality)
                if kind == "footage":
                    self.assertEqual(store.export_plan(proj)["drafts"], 0)

                # Compatible with choose_take and remove_takes
                store.choose_take(proj, "c1", "t_aud")
                self.assertEqual(clip["active"], "t_aud")
                self.assertEqual(proj["timeline"], timeline_before)
                if kind == "footage":
                    self.assertEqual(store.export_plan(proj)["drafts"], 0)

                store.remove_takes(proj, "c1", ["t_orig"])
                self.assertEqual([t["id"] for t in clip["takes"]], ["t_aud"])
                if kind == "footage":
                    with self.assertRaises(ValueError):
                        store.remove_takes(proj, "c1", ["t_aud"])

    def test_audio_edit_archive_and_retarget_compatibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "demo")
            os.makedirs(base)
            proj, clip, source = self._sample_project(kind="footage", quality="footage")
            asset = {"file": "dub.wav", "subfolder": f"{ROOT}/demo/assets"}
            _, edit = store.clean_audio_edit(clip, {"take": "t_orig", "mode": "replace", "in": 10, "out": 50, "audio": asset, "name": "dub.wav"})
            new_take = store.build_audio_edit_take(
                source, "t_aud", "c1_t_aud.mp4", f"{ROOT}/demo/clips",
                {"poster": "c1_t_aud.jpg", "frames": 72, "strip": {"sprite": "c1_t_aud.strip.jpg", "peaks": "c1_t_aud.peaks.json"}},
                edit,
            )
            store.attach_audio_edit_take(proj, "c1", "t_orig", new_take)

            for rel in (
                "clips/c1_t_orig.mp4", "clips/c1_t_orig.jpg",
                "clips/c1_t_aud.mp4", "clips/c1_t_aud.jpg", "clips/c1_t_aud.strip.jpg", "clips/c1_t_aud.peaks.json",
                "assets/dub.wav",
            ):
                full = os.path.join(base, rel)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "wb") as f:
                    f.write(b"media")

            # While original is active, "cut" drops the inactive audio-edited take and its unused asset
            cut_paths, cut_outside = archive.files_for(base, ROOT, "demo", archive.trimmed(proj, "cut"), "cut")
            self.assertEqual(cut_outside, [])
            self.assertIn("clips/c1_t_orig.mp4", cut_paths)
            self.assertNotIn("clips/c1_t_aud.mp4", cut_paths)
            self.assertNotIn("assets/dub.wav", cut_paths)

            # Once the audio-edited take is active, "cut" and "text" (footage) pack it + companions + uploaded audio asset
            store.choose_take(proj, "c1", "t_aud")
            for keep in ("all", "cut", "text"):
                paths, outside = archive.files_for(base, ROOT, "demo", archive.trimmed(proj, keep), keep)
                self.assertEqual(outside, [], keep)
                self.assertTrue({"clips/c1_t_aud.mp4", "clips/c1_t_aud.jpg", "clips/c1_t_aud.strip.jpg",
                                 "clips/c1_t_aud.peaks.json", "assets/dub.wav"} <= set(paths), keep)

            # Pack -> unpack -> retarget preserves audio_edit asset subfolder
            zip_path = os.path.join(tmp, "demo.zip")
            archive.pack(base, ROOT, "demo", proj, "cut", zip_path, release="0.18.1")
            opened_dir = os.path.join(tmp, "opened")
            _, unpacked = archive.unpack(zip_path, opened_dir)
            moved = store.retarget(unpacked, "demo", "opened")
            moved_take = moved["clips"][0]["takes"][0]
            self.assertEqual(moved_take["subfolder"], f"{ROOT}/opened/clips")
            self.assertEqual(moved_take["audio_edit"]["audio"]["subfolder"], f"{ROOT}/opened/assets")
            self.assertTrue(os.path.isfile(os.path.join(opened_dir, "clips", "c1_t_aud.mp4")))
            self.assertTrue(os.path.isfile(os.path.join(opened_dir, "assets", "dub.wav")))

    def test_plan_audio_regenerate_wires_h3_prompt_edit_graph_and_validates_bounds(self):
        hyperflow = set(store.PROFILES["hyperflow"]["unet"] + store.PROFILES["hyperflow"]["unet_text"])
        for kind, quality in (("footage", "footage"), ("generated", "draft"), ("generated", "final")):
            with self.subTest(kind=kind, quality=quality):
                proj, clip, source = self._sample_project(kind=kind, quality=quality)
                source["frames"] = 120
                clip["track"] = {"file": "bg.wav", "subfolder": f"{ROOT}/demo/assets", "from": 0.0}
                job, graph = store.plan_audio_regenerate(
                    proj, "demo", "c1",
                    {"take": "t_orig", "in": 24, "out": 96, "prompt": "Rain on a tin roof and thunder."},
                    seed=1234, available=hyperflow,
                )
                # Uses existing H3 ref2va prompt-edit graph with video reference only (no old ref_video_audio)
                self.assertEqual(graph["213"]["class_type"], "H3LoadClip")
                self.assertEqual(graph["213"]["inputs"], {
                    "file": f"{ROOT}/demo/clips/c1_t_orig.mp4",
                    "first": 24, "last": 96, "reference_only": True,
                })
                take_in = graph["10"]["inputs"]
                self.assertEqual(take_in["checkpoint"], "ref2va")
                self.assertEqual(take_in["length"], 73)  # snap_grid_frames(72) == 73
                self.assertEqual(take_in["ref_videos.ref_video_0"], ["213", 0])
                self.assertNotIn("ref_video_audios.ref_video_audio_0", take_in)
                self.assertEqual(take_in["audio_vae"], ["4", 0])
                self.assertEqual(take_in["audio_hold"], "off")
                self.assertIn("<Video 1>", take_in["prompt"])
                self.assertIn("Rain on a tin roof and thunder.", take_in["prompt"])
                # Audio decode + SaveVideo present; no H3SaveHold since picture frames come from source
                self.assertEqual(graph["17"]["class_type"], "VAEDecodeAudio")
                self.assertEqual(graph["18"]["inputs"]["audio"], ["17", 0])
                self.assertEqual(graph["19"]["class_type"], "SaveVideo")
                self.assertNotIn("20", graph)
                self.assertNotIn("61", graph)  # old track not held over regenerated audio

                # Job carries independent audio_edit metadata (never job["edit"])
                self.assertNotIn("edit", job)
                self.assertEqual(job["quality"], quality)
                self.assertEqual(job["audio_edit"]["mode"], "regenerate")
                self.assertEqual((job["audio_edit"]["in"], job["audio_edit"]["out"]), (24, 96))
                self.assertEqual(job["audio_edit"]["prompt"], "Rain on a tin roof and thunder.")
                self.assertEqual(job["source_take"]["id"], "t_orig")

        # Rejects out-of-range durations (<2s, >15s), empty prompt, uploaded audio, or busy clip
        proj, clip, source = self._sample_project(kind="footage", quality="footage")
        source["frames"] = 480
        for bad in (
            {"take": "t_orig", "in": 0, "out": 47, "prompt": "Too short"},
            {"take": "t_orig", "in": 0, "out": 361, "prompt": "Too long"},
            {"take": "t_orig", "in": 0, "out": 72, "prompt": "   "},
            {"take": "t_orig", "in": 0, "out": 72, "prompt": "Ok", "audio": {"file": "a.wav", "subfolder": ""}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                store.plan_audio_regenerate(proj, "demo", "c1", bad, available=hyperflow)

        proj["pending"] = [{"id": "busy-1", "clip": "c1", "take": "t_busy"}]
        with self.assertRaisesRegex(ValueError, "already rendering"):
            store.plan_audio_regenerate(proj, "demo", "c1", {"take": "t_orig", "in": 0, "out": 72, "prompt": "Hi"}, available=hyperflow)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe")
class AudioEditApiAndFfmpegTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.models_dir = os.path.join(self.tmp.name, "models")
        self.output_dir = os.path.join(self.tmp.name, "output")
        os.makedirs(self.models_dir, exist_ok=True)
        os.makedirs(self.output_dir, exist_ok=True)
        self.api, self.folder_paths, self.comfy_nodes, self.server = _load_editor_api(self.models_dir, self.output_dir)

        self.folder = "demo"
        self.proj_dir = os.path.join(self.output_dir, ROOT, self.folder)
        self.clips_dir = os.path.join(self.proj_dir, "clips")
        self.assets_dir = os.path.join(self.proj_dir, "assets")
        os.makedirs(self.clips_dir, exist_ok=True)
        os.makedirs(self.assets_dir, exist_ok=True)

        # Synthetic 3s (72 frames @ 24fps) moving pattern video with 440 Hz tone
        self.source_video = os.path.join(self.clips_dir, "c1_t1.mp4")
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=24:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-frames:v", "72",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            self.source_video,
        ], check=True)

        # Synthetic 3s silent video (no audio stream)
        self.silent_video = os.path.join(self.clips_dir, "c2_t1.mp4")
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=24:duration=3",
            "-frames:v", "72",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an",
            self.silent_video,
        ], check=True)

        # Replacement audio 1: mono 22050 Hz 880 Hz sine (3.0s, longer than a 1s partial range)
        self.tone_880 = os.path.join(self.assets_dir, "tone880.wav")
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=22050:duration=3",
            "-ac", "1", "-ar", "22050", self.tone_880,
        ], check=True)

        # Replacement audio 2: short 0.5s 1320 Hz stereo tone (shorter than 3s full clip)
        self.tone_short = os.path.join(self.assets_dir, "short1320.wav")
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=1320:sample_rate=48000:duration=0.5",
            "-ac", "2", "-ar", "48000", self.tone_short,
        ], check=True)

        self.project_data = {
            "name": "Demo",
            "revision": 1,
            "clips": [
                {
                    "id": "c1",
                    "name": "Footage 1",
                    "kind": "footage",
                    "action": "",
                    "seconds": 3,
                    "active": "t1",
                    "takes": [{
                        "id": "t1",
                        "file": "c1_t1.mp4",
                        "subfolder": f"{ROOT}/{self.folder}/clips",
                        "poster": "c1_t1.jpg",
                        "frames": 72,
                        "quality": "footage",
                        "seed": None,
                        "size": [160, 120],
                    }],
                },
                {
                    "id": "c2",
                    "name": "Generated Silent",
                    "action": "A quiet scene.",
                    "seconds": 3,
                    "active": "t1",
                    "takes": [{
                        "id": "t1",
                        "file": "c2_t1.mp4",
                        "subfolder": f"{ROOT}/{self.folder}/clips",
                        "poster": "c2_t1.jpg",
                        "frames": 72,
                        "quality": "draft",
                        "seed": 77,
                        "size": [160, 120],
                    }],
                },
            ],
            "timeline": [
                {"id": "i1", "clip": "c1", "start": 0, "in": 6, "out": 66},
                {"id": "i2", "clip": "c2", "start": 60, "in": 0, "out": 72},
            ],
        }
        with open(os.path.join(self.proj_dir, "project.json"), "w", encoding="utf-8") as f:
            json.dump(self.project_data, f)

    def tearDown(self):
        self.tmp.cleanup()

    def _run_with_stubs(self):
        return mock.patch.dict(sys.modules, {
            "folder_paths": self.folder_paths,
            "nodes": self.comfy_nodes,
            "server": self.server,
        })

    async def test_route_registered_and_partial_replace_preserves_picture_and_outer_audio(self):
        route_paths = {(m, p) for m, p, _ in self.api.ROUTES}
        self.assertIn(("POST", "/h3take/api/project/{name}/audio-edit"), route_paths)

        req = _FakeRequest(self.folder, {
            "clip": "c1",
            "take": "t1",
            "mode": "replace",
            "in": 24,
            "out": 48,
            "audio": {"file": "tone880.wav", "subfolder": f"{ROOT}/{self.folder}/assets"},
            "name": "replacement_880.wav",
            "client": "cli-1",
        })
        with self._run_with_stubs():
            resp = await self.api.audio_edit(req)

        self.assertEqual(resp.status, 200, resp.text)
        body = json.loads(resp.text)
        self.assertEqual(body["previous_revision"], 1)
        self.assertEqual(body["revision"], 2)

        # Original cut selection & timeline untouched; new take appended
        clip = next(c for c in body["project"]["clips"] if c["id"] == "c1")
        self.assertEqual(clip["active"], "t1")
        self.assertEqual(len(clip["takes"]), 2)
        self.assertEqual(body["project"]["timeline"], self.project_data["timeline"])

        new_take = body["take"]
        self.assertEqual(new_take["frames"], 72)
        self.assertEqual(new_take["quality"], "footage")
        self.assertEqual(new_take["audio_edit"]["mode"], "replace")
        self.assertEqual((new_take["audio_edit"]["in"], new_take["audio_edit"]["out"]), (24, 48))
        self.assertEqual(new_take["audio_edit"]["name"], "replacement_880.wav")
        self.assertEqual(new_take["audio_edit"]["take"], "t1")

        # History revision recorded
        hist_path = os.path.join(self.proj_dir, "history", "000002.json")
        self.assertTrue(os.path.isfile(hist_path))
        with open(hist_path, encoding="utf-8") as f:
            hist = json.load(f)
        self.assertEqual(hist["source"], "audio_edit")

        # Picture frames are bit-for-bit/pixel-for-pixel identical
        out_path = os.path.join(self.clips_dir, new_take["file"])
        self.assertTrue(os.path.isfile(out_path))
        src_frames = _decode_rgb_frames(self.source_video, 160, 120)
        out_frames = _decode_rgb_frames(out_path, 160, 120)
        self.assertEqual(out_frames.shape, (72, 120, 160, 3))
        self.assertTrue(np.array_equal(src_frames, out_frames))

        # Audio normalized to 48kHz stereo, 440Hz before/after and 880Hz inside [1s, 2s)
        meta = _audio_stream_meta(out_path)
        self.assertEqual((int(meta["sample_rate"]), int(meta["channels"])), (48000, 2))
        pcm = _decode_pcm(out_path)
        pre_rms, pre_hz = _region_rms_and_freq(pcm, 0.15, 0.85)
        mid_rms, mid_hz = _region_rms_and_freq(pcm, 1.15, 1.85)
        suf_rms, suf_hz = _region_rms_and_freq(pcm, 2.15, 2.85)
        self.assertGreater(pre_rms, 0.05)
        self.assertAlmostEqual(pre_hz, 440.0, delta=15.0)
        self.assertGreater(mid_rms, 0.05)
        self.assertAlmostEqual(mid_hz, 880.0, delta=15.0)
        self.assertGreater(suf_rms, 0.05)
        self.assertAlmostEqual(suf_hz, 440.0, delta=15.0)

    async def test_partial_mute_silences_only_marked_range_and_preserves_outer_audio(self):
        req = _FakeRequest(self.folder, {
            "clip": "c1",
            "take": "t1",
            "mode": "mute",
            "in": 24,
            "out": 48,
        })
        with self._run_with_stubs():
            resp = await self.api.audio_edit(req)

        self.assertEqual(resp.status, 200, resp.text)
        body = json.loads(resp.text)
        new_take = body["take"]
        out_path = os.path.join(self.clips_dir, new_take["file"])

        src_frames = _decode_rgb_frames(self.source_video, 160, 120)
        out_frames = _decode_rgb_frames(out_path, 160, 120)
        self.assertTrue(np.array_equal(src_frames, out_frames))

        pcm = _decode_pcm(out_path)
        pre_rms, pre_hz = _region_rms_and_freq(pcm, 0.15, 0.85)
        mid_rms, _ = _region_rms_and_freq(pcm, 1.15, 1.85)
        suf_rms, suf_hz = _region_rms_and_freq(pcm, 2.15, 2.85)
        self.assertGreater(pre_rms, 0.05)
        self.assertAlmostEqual(pre_hz, 440.0, delta=15.0)
        self.assertLess(mid_rms, 0.005)
        self.assertGreater(suf_rms, 0.05)
        self.assertAlmostEqual(suf_hz, 440.0, delta=15.0)

        # Also cover edge-anchored partial ranges: start-only [0, 24) and end-only [48, 72)
        for first, last, quiet_region, loud_region in (
            (0, 24, (0.15, 0.85), (1.15, 2.85)),
            (48, 72, (2.15, 2.85), (0.15, 1.85)),
        ):
            with self.subTest(first=first, last=last), self._run_with_stubs():
                edge_resp = await self.api.audio_edit(_FakeRequest(self.folder, {
                    "clip": "c1", "take": "t1", "mode": "mute", "in": first, "out": last,
                }))
                self.assertEqual(edge_resp.status, 200, edge_resp.text)
                edge_path = os.path.join(self.clips_dir, json.loads(edge_resp.text)["take"]["file"])
                edge_pcm = _decode_pcm(edge_path)
                q_rms, _ = _region_rms_and_freq(edge_pcm, *quiet_region)
                l_rms, l_hz = _region_rms_and_freq(edge_pcm, *loud_region)
                self.assertLess(q_rms, 0.005)
                self.assertGreater(l_rms, 0.05)
                self.assertAlmostEqual(l_hz, 440.0, delta=15.0)

    async def test_full_clip_replace_pads_short_audio_and_silent_source_partial_replace_works(self):
        # Full clip replace on generated draft take with shorter 0.5s audio
        req_full = _FakeRequest(self.folder, {
            "clip": "c2",
            "take": "t1",
            "mode": "replace",
            "audio": {"file": "short1320.wav", "subfolder": f"{ROOT}/{self.folder}/assets"},
        })
        with self._run_with_stubs():
            resp = await self.api.audio_edit(req_full)
        self.assertEqual(resp.status, 200, resp.text)
        full_take = json.loads(resp.text)["take"]
        self.assertEqual((full_take["quality"], full_take["seed"]), ("draft", 77))
        self.assertEqual((full_take["audio_edit"]["in"], full_take["audio_edit"]["out"]), (0, 72))
        out_full = os.path.join(self.clips_dir, full_take["file"])
        pcm_full = _decode_pcm(out_full)
        head_rms, head_hz = _region_rms_and_freq(pcm_full, 0.10, 0.40)
        tail_rms, _ = _region_rms_and_freq(pcm_full, 0.80, 2.80)
        self.assertGreater(head_rms, 0.05)
        self.assertAlmostEqual(head_hz, 1320.0, delta=20.0)
        self.assertLess(tail_rms, 0.005)
        self.assertEqual(_decode_rgb_frames(out_full, 160, 120).shape[0], 72)

        # Partial replace on silent (no audio stream) source clip
        req_part = _FakeRequest(self.folder, {
            "clip": "c2",
            "take": "t1",
            "mode": "replace",
            "in": 24,
            "out": 48,
            "audio": {"file": "tone880.wav", "subfolder": f"{ROOT}/{self.folder}/assets"},
        })
        with self._run_with_stubs():
            resp2 = await self.api.audio_edit(req_part)
        self.assertEqual(resp2.status, 200, resp2.text)
        out_part = os.path.join(self.clips_dir, json.loads(resp2.text)["take"]["file"])
        pcm_part = _decode_pcm(out_part)
        pre_rms, _ = _region_rms_and_freq(pcm_part, 0.15, 0.85)
        mid_rms, mid_hz = _region_rms_and_freq(pcm_part, 1.15, 1.85)
        suf_rms, _ = _region_rms_and_freq(pcm_part, 2.15, 2.85)
        self.assertLess(pre_rms, 0.005)
        self.assertGreater(mid_rms, 0.05)
        self.assertAlmostEqual(mid_hz, 880.0, delta=15.0)
        self.assertLess(suf_rms, 0.005)

        # Full mute on voiced source
        req_mute = _FakeRequest(self.folder, {"clip": "c1", "take": "t1", "mode": "mute"})
        with self._run_with_stubs():
            resp3 = await self.api.audio_edit(req_mute)
        self.assertEqual(resp3.status, 200, resp3.text)
        out_mute = os.path.join(self.clips_dir, json.loads(resp3.text)["take"]["file"])
        pcm_mute = _decode_pcm(out_mute)
        whole_rms, _ = _region_rms_and_freq(pcm_mute, 0.10, 2.90)
        self.assertLess(whole_rms, 0.005)

    async def test_confinement_and_corrupt_audio_are_refused(self):
        # Audio asset in another project must be refused
        other_assets = os.path.join(self.output_dir, ROOT, "other", "assets")
        os.makedirs(other_assets, exist_ok=True)
        shutil.copyfile(self.tone_880, os.path.join(other_assets, "secret.wav"))

        # Corrupt non-audio file disguised as .wav in this project's assets
        corrupt = os.path.join(self.assets_dir, "corrupt.wav")
        with open(corrupt, "wb") as f:
            f.write(b"this is definitely not a wav file")

        cases = [
            {"file": "secret.wav", "subfolder": f"{ROOT}/other/assets"},
            {"file": "secret.wav", "subfolder": f"{ROOT}/{self.folder}/assets/../../other/assets"},
            {"file": "../clips/c1_t1.mp4", "subfolder": f"{ROOT}/{self.folder}/assets"},
            {"file": "c1_t1.mp4", "subfolder": f"{ROOT}/{self.folder}/clips"},
            {"file": "corrupt.wav", "subfolder": f"{ROOT}/{self.folder}/assets"},
        ]
        for audio_ref in cases:
            with self.subTest(audio_ref=audio_ref), self._run_with_stubs():
                resp = await self.api.audio_edit(_FakeRequest(self.folder, {
                    "clip": "c1", "take": "t1", "mode": "replace", "audio": audio_ref,
                }))
                self.assertEqual(resp.status, 400, resp.text)

    async def test_stale_source_removed_mid_ffmpeg_returns_409_and_cleans_up_files(self):
        real_assemble = self.api.assemble_audio_edit
        created_targets = []

        async def assemble_and_remove_source(source_path, target_path, edit, audio_path=None):
            created_targets.append(target_path)
            result = await real_assemble(source_path, target_path, edit, audio_path=audio_path)
            # Simulate another writer removing the source take while FFmpeg ran
            proj_path = os.path.join(self.proj_dir, "project.json")
            with open(proj_path, encoding="utf-8") as f:
                latest = json.load(f)
            latest["clips"][0]["takes"] = []
            latest["clips"][0]["active"] = None
            with open(proj_path, "w", encoding="utf-8") as f:
                json.dump(latest, f)
            return result

        with self._run_with_stubs(), mock.patch.object(self.api, "assemble_audio_edit", side_effect=assemble_and_remove_source):
            resp = await self.api.audio_edit(_FakeRequest(self.folder, {
                "clip": "c1", "take": "t1", "mode": "mute", "in": 0, "out": 24,
            }))

        self.assertEqual(resp.status, 409, resp.text)
        self.assertEqual(len(created_targets), 1)
        base = os.path.splitext(created_targets[0])[0]
        for suffix in (".mp4", ".jpg", ".strip.jpg", ".peaks.json"):
            self.assertFalse(os.path.exists(base + suffix), f"orphan file left behind: {base + suffix}")

    async def test_redo_sound_queue_and_watcher_preserve_picture_hashes_and_range_signal(self):
        # Create a 5-second (120f) footage source take with 440 Hz tone and distinct moving frames
        src_5s = os.path.join(self.clips_dir, "c3_t1.mp4")
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=24:duration=5",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=5",
            "-frames:v", "120",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            src_5s,
        ], check=True)
        src_hashes = _frame_hashes(src_5s, 160, 120)
        self.assertEqual(len(src_hashes), 120)

        proj_path = os.path.join(self.proj_dir, "project.json")
        with open(proj_path, encoding="utf-8") as f:
            data = json.load(f)
        data["clips"].append({
            "id": "c3",
            "name": "Street Scene",
            "kind": "footage",
            "action": "",
            "seconds": 5,
            "active": "t1",
            "takes": [{
                "id": "t1",
                "file": "c3_t1.mp4",
                "subfolder": f"{ROOT}/{self.folder}/clips",
                "poster": "c3_t1.jpg",
                "frames": 120,
                "quality": "footage",
                "seed": None,
                "size": [160, 120],
            }],
        })
        data["timeline"].append({"id": "i3", "clip": "c3", "start": 132, "in": 12, "out": 108})
        timeline_before = copy.deepcopy(data["timeline"])
        with open(proj_path, "w", encoding="utf-8") as f:
            json.dump(data, f)

        hyperflow = set(store.PROFILES["hyperflow"]["unet"] + store.PROFILES["hyperflow"]["unet_text"])
        queued_graphs = []
        watcher_calls = []

        async def fake_queue_prompt(graph, client_id=None):
            queued_graphs.append((graph, client_id))
            return "prompt-redo-1"

        # 1. Queue Redo sound over [24, 96) (1.0s..4.0s = 72f -> H3 snapped length 73f)
        with self._run_with_stubs(), \
             mock.patch.object(self.api, "available_models", return_value=hyperflow), \
             mock.patch.object(self.api, "installed_patches", return_value=[]), \
             mock.patch.object(self.api, "queue_prompt", side_effect=fake_queue_prompt), \
             mock.patch.object(self.api, "ensure_watcher", side_effect=lambda: watcher_calls.append(True)):
            resp = await self.api.audio_edit(_FakeRequest(self.folder, {
                "clip": "c3",
                "take": "t1",
                "mode": "regenerate",
                "in": 24,
                "out": 96,
                "prompt": "Loud crowd cheering and applause.",
                "seed": 555,
                "client": "cli-redo",
            }))

        self.assertEqual(resp.status, 200, resp.text)
        queued = json.loads(resp.text)
        self.assertEqual(queued["job"]["id"], "prompt-redo-1")
        self.assertEqual(len(queued_graphs), 1)
        self.assertEqual(len(watcher_calls), 1)
        graph = queued_graphs[0][0]
        self.assertEqual(graph["213"]["inputs"]["first"], 24)
        self.assertEqual(graph["213"]["inputs"]["last"], 96)
        self.assertEqual(graph["10"]["inputs"]["length"], 73)
        self.assertEqual(graph["10"]["inputs"]["checkpoint"], "ref2va")
        self.assertEqual(graph["10"]["inputs"]["ref_videos.ref_video_0"], ["213", 0])
        self.assertNotIn("20", graph)

        # 2. Simulate ComfyUI saving a 73-frame generated movie with SOLID RED video + 1000 Hz audio
        take_id = queued["job"]["take"]
        gen_name = f"c3_{take_id}_00001_.mp4"
        gen_path = os.path.join(self.clips_dir, gen_name)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=red:size=320x180:rate=24:duration=3.042",
            "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=3.042",
            "-frames:v", "73",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            gen_path,
        ], check=True)

        # 3. Run persistent render watcher (watch_once) with stubbed ComfyUI history
        history_entry = {
            "prompt-redo-1": {
                "outputs": {"19": {"images": [{"filename": gen_name, "subfolder": f"{ROOT}/{self.folder}/clips"}]}},
                "status": {"status_str": "success", "messages": []},
            }
        }
        self.server.PromptServer.instance.prompt_queue = types.SimpleNamespace(
            get_current_queue=lambda: ([], []),
            get_history=lambda prompt_id=None: history_entry,
        )
        self.api.WATCHING["folders"] = {self.folder}
        self.api.WATCHING["scanned"] = 1e12

        with self._run_with_stubs(), \
             mock.patch.object(self.api, "assemble_prompt_edit", side_effect=AssertionError("must not call assemble_prompt_edit")):
            await self.api.watch_once()

        with open(proj_path, encoding="utf-8") as f:
            after = json.load(f)
        self.assertEqual(after["pending"], [])
        self.assertEqual(after["timeline"], timeline_before)
        c3 = next(c for c in after["clips"] if c["id"] == "c3")
        self.assertEqual(c3["active"], "t1")  # inactive alternate take
        self.assertEqual(len(c3["takes"]), 2)
        new_take = c3["takes"][1]
        self.assertEqual(new_take["id"], take_id)
        self.assertEqual(new_take["quality"], "footage")
        self.assertEqual(new_take["frames"], 120)
        self.assertNotIn("edit", new_take)
        self.assertEqual(new_take["audio_edit"], {
            "take": "t1", "mode": "regenerate", "in": 24, "out": 96,
            "prompt": "Loud crowd cheering and applause.", "seed": 555,
        })
        # Intermediate generated movie removed; final _audio.mp4 exists
        self.assertFalse(os.path.exists(gen_path))
        out_path = os.path.join(self.clips_dir, new_take["file"])
        self.assertTrue(os.path.isfile(out_path))

        # Every single picture frame SHA-256 hash matches source (0 red frames leaked)
        out_hashes = _frame_hashes(out_path, 160, 120)
        self.assertEqual(out_hashes, src_hashes)

        # Audio signal by range: 440 Hz before [24], 1000 Hz inside [24, 96), 440 Hz after [96]
        pcm = _decode_pcm(out_path)
        pre_rms, pre_hz = _region_rms_and_freq(pcm, 0.15, 0.85)
        mid_rms, mid_hz = _region_rms_and_freq(pcm, 1.20, 3.80)
        suf_rms, suf_hz = _region_rms_and_freq(pcm, 4.15, 4.85)
        self.assertGreater(pre_rms, 0.05)
        self.assertAlmostEqual(pre_hz, 440.0, delta=15.0)
        self.assertGreater(mid_rms, 0.05)
        self.assertAlmostEqual(mid_hz, 1000.0, delta=15.0)
        self.assertGreater(suf_rms, 0.05)
        self.assertAlmostEqual(suf_hz, 440.0, delta=15.0)

        # Archive compatibility once active
        store.choose_take(after, "c3", take_id)
        paths, outside = archive.files_for(self.proj_dir, ROOT, self.folder, archive.trimmed(after, "cut"), "cut")
        self.assertEqual(outside, [])
        self.assertIn("clips/" + new_take["file"], paths)
        self.assertIn("clips/" + new_take["poster"], paths)

    async def test_redo_sound_stale_source_removed_before_watcher_finishes_cleans_up_files(self):
        hyperflow = set(store.PROFILES["hyperflow"]["unet"] + store.PROFILES["hyperflow"]["unet_text"])
        with self._run_with_stubs(), \
             mock.patch.object(self.api, "available_models", return_value=hyperflow), \
             mock.patch.object(self.api, "installed_patches", return_value=[]), \
             mock.patch.object(self.api, "queue_prompt", return_value="prompt-stale-1"), \
             mock.patch.object(self.api, "ensure_watcher"):
            resp = await self.api.audio_edit(_FakeRequest(self.folder, {
                "clip": "c1", "take": "t1", "mode": "regenerate", "in": 0, "out": 72,
                "prompt": "Wind howling.", "seed": 99,
            }))
        self.assertEqual(resp.status, 200, resp.text)
        take_id = json.loads(resp.text)["job"]["take"]

        # Create generated render movie
        gen_name = f"c1_{take_id}_00001_.mp4"
        gen_path = os.path.join(self.clips_dir, gen_name)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=blue:size=160x120:rate=24:duration=3.042",
            "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=3.042",
            "-frames:v", "73",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            gen_path,
        ], check=True)

        # Remove source take from project.json while render was in progress
        proj_path = os.path.join(self.proj_dir, "project.json")
        with open(proj_path, encoding="utf-8") as f:
            latest = json.load(f)
        latest["clips"][0]["takes"] = []
        latest["clips"][0]["active"] = None
        with open(proj_path, "w", encoding="utf-8") as f:
            json.dump(latest, f)

        history_entry = {
            "prompt-stale-1": {
                "outputs": {"19": {"images": [{"filename": gen_name, "subfolder": f"{ROOT}/{self.folder}/clips"}]}},
                "status": {"status_str": "success", "messages": []},
            }
        }
        self.server.PromptServer.instance.prompt_queue = types.SimpleNamespace(
            get_current_queue=lambda: ([], []),
            get_history=lambda prompt_id=None: history_entry,
        )
        self.api.WATCHING["folders"] = {self.folder}
        self.api.WATCHING["scanned"] = 1e12

        with self._run_with_stubs():
            await self.api.watch_once()

        with open(proj_path, encoding="utf-8") as f:
            after = json.load(f)
        self.assertEqual(after["pending"], [])
        self.assertEqual(after["clips"][0]["takes"], [])
        base = os.path.join(self.clips_dir, f"c1_{take_id}_00001__audio")
        for suffix in (".mp4", ".jpg", ".strip.jpg", ".peaks.json"):
            self.assertFalse(os.path.exists(base + suffix), f"orphan file left behind: {base + suffix}")


if __name__ == "__main__":
    unittest.main()
