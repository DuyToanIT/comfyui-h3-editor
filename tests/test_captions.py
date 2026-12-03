"""Unit and real-FFmpeg integration tests for timeline captions."""

import asyncio
import copy
import importlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import wave
from unittest import mock

import archive
import captions
import media
import project as store

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _have_ffmpeg():
    try:
        media.ffmpeg()
        return True
    except RuntimeError:
        return False


def _have_pil():
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


def _find_any_ttf():
    for group in captions._SYSTEM_FONT_CANDIDATES.values():
        for path in group:
            if path.lower().endswith((".ttf", ".otf")) and os.path.isfile(path):
                return path
    return None


def _make_synthetic_clip(path, width=320, height=180, seconds=4, color="blue", freq=440):
    """Create a synthetic H.264/AAC MP4 clip with solid background color and sine tone."""
    cmd = media.command([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s={width}x{height}:r={store.FPS}:d={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={seconds}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path,
    ])
    subprocess.run(cmd, capture_output=True, check=True)


def _decode_rgb_frame(video_path, frame_idx, width, height):
    raw = subprocess.check_output(media.command([
        "ffmpeg", "-v", "error", "-i", video_path,
        "-vf", f"select=eq(n\\,{frame_idx})", "-frames:v", "1",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]))
    assert len(raw) == width * height * 3, f"expected {width * height * 3} bytes, got {len(raw)}"
    return raw


def _count_frames(video_path):
    raw = subprocess.check_output(media.command([
        "ffmpeg", "-v", "error", "-i", video_path,
        "-f", "rawvideo", "-pix_fmt", "gray", "-s", "8x8", "-",
    ]))
    return len(raw) // 64


def _non_blue_pixels_in_bottom_half(raw, width, height):
    """Count pixels in the lower half that deviate noticeably from pure blue (0, 0, 255)."""
    changed = 0
    for y in range(height // 2, height):
        row_off = y * width * 3
        for x in range(width):
            idx = row_off + x * 3
            r, g, b = raw[idx], raw[idx + 1], raw[idx + 2]
            if r > 35 or g > 35 or b < 200:
                changed += 1
    return changed


def _load_editor_api(models_dir, output_dir):
    pkg_name = "_h3_captions_api_test_pkg"
    folder_paths = types.ModuleType("folder_paths")
    folder_paths.models_dir = str(models_dir)
    folder_paths.folder_names_and_paths = {
        k: ([os.path.join(str(models_dir), k)], {".safetensors"})
        for k in ("diffusion_models", "unet_gguf", "loras", "latent_upscale_models",
                  "text_encoders", "clip", "vae", "checkpoints", "model_patches", "background_removal")
    }
    folder_paths.filename_list_cache = {}
    folder_paths.get_output_directory = lambda: str(output_dir)
    folder_paths.get_input_directory = lambda: str(output_dir)
    folder_paths.get_user_directory = lambda: str(output_dir)
    folder_paths.get_folder_paths = lambda kind: [os.path.join(str(models_dir), kind)]
    folder_paths.get_filename_list = lambda kind: []

    comfy_nodes = types.ModuleType("nodes")
    comfy_nodes.NODE_CLASS_MAPPINGS = {}

    server_mod = types.ModuleType("server")
    server_mod.PromptServer = types.SimpleNamespace(
        instance=types.SimpleNamespace(send_sync=lambda *a, **kw: None)
    )

    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(REPO_ROOT)]
    patched = {
        "folder_paths": folder_paths,
        "nodes": comfy_nodes,
        "server": server_mod,
        pkg_name: pkg,
        f"{pkg_name}.project": store,
        f"{pkg_name}.captions": captions,
        f"{pkg_name}.archive": archive,
        f"{pkg_name}.media": media,
    }
    for sub in ("fetch", "cuts", "listen", "lips", "scene", "detail", "vosr2", "looks", "patches", "policy", "hybrid", "hold_cache"):
        patched[f"{pkg_name}.{sub}"] = importlib.import_module(sub)

    with mock.patch.dict(sys.modules, patched):
        spec = importlib.util.spec_from_file_location(f"{pkg_name}.editor_api", REPO_ROOT / "editor_api.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[f"{pkg_name}.editor_api"] = mod
        spec.loader.exec_module(mod)
        return mod


class _FakeRequest:
    def __init__(self, *, match_info=None, query=None, json_body=None, content_type="application/json", post_data=None):
        self.match_info = match_info or {}
        self.query = query or {}
        self._json = json_body
        self.content_type = content_type
        self._post = post_data or {}

    async def json(self):
        if isinstance(self._json, Exception):
            raise self._json
        return self._json

    async def post(self):
        return self._post


class _FakeFilePart:
    def __init__(self, filename, data):
        self.filename = filename
        self.file = io.BytesIO(data)


def _sample_project(frames=96):
    project = store.new_project("Caption Demo")
    project["clips"] = [{
        "id": "c1",
        "name": "Shot 1",
        "kind": "footage",
        "takes": [{"id": "t1", "file": "clip.mp4", "subfolder": "h3take_projects/caption-demo/clips",
                   "frames": frames, "size": [320, 180]}],
        "active": "t1",
    }]
    project["timeline"] = [{"id": "i1", "clip": "c1", "start": 0, "in": 0, "out": frames}]
    return project


class CaptionsModelAndLegacyTest(unittest.TestCase):
    def test_older_project_without_captions_stays_clean_and_compatible(self):
        legacy = _sample_project()
        self.assertNotIn("captions", legacy)

        plan = store.export_plan(legacy)
        self.assertEqual(plan["captions"], 0)
        self.assertFalse(plan["captions_burn_in"])

        sliced = store.slice_project(legacy, 12, 60)
        self.assertNotIn("captions", sliced)

        merged = store.merge_editor_save(legacy, copy.deepcopy(legacy), copy.deepcopy(legacy))
        self.assertNotIn("captions", merged)

        summary = store.describe(legacy)
        self.assertNotIn("captions", summary)

        args = store.export_command(legacy, {"c1": "/tmp/a.mp4"}, "/tmp/out.mp4")
        self.assertNotIn("captions.ffconcat", " ".join(args))
        self.assertNotIn("capout", args[args.index("-filter_complex") + 1])

        view = captions.project_captions(legacy)
        self.assertEqual(view["cues"], [])
        self.assertNotIn("captions", legacy)

    def test_ops_and_three_way_revision_merge_preserve_caption_edits(self):
        base = _sample_project()
        names = {}
        first = store.apply_op(base, {"op": "add_caption", "as": "one",
                                      "fields": {"start": 0, "end": 24, "text": "Opening line"}}, names)
        second = store.apply_op(base, {"op": "add_caption", "as": "two",
                                       "fields": {"start": 30, "end": 60, "text": "Second line"}}, names)
        store.apply_op(base, {"op": "set_captions", "fields": {"style": {"preset": "box", "position": "top"}}}, names)
        self.assertEqual(store.describe(base)["captions"], {"enabled": True, "burn_in": True, "preset": "box", "cues": 2})

        # Concurrent edits to different cues merge cleanly via cue IDs.
        mine = copy.deepcopy(base)
        theirs = copy.deepcopy(base)
        store.apply_op(mine, {"op": "update_caption", "caption": first["caption"], "fields": {"text": "Edited first"}}, {})
        store.apply_op(theirs, {"op": "update_caption", "caption": second["caption"], "fields": {"end": 72}}, {})
        merged = store.merge_editor_save(base, mine, theirs)
        by_id = {c["id"]: c for c in merged["captions"]["cues"]}
        self.assertEqual(by_id[first["caption"]]["text"], "Edited first")
        self.assertEqual(by_id[second["caption"]]["end"], 72)

        # Removal wins over untouched cue in merge; restore_revision brings it back cleanly.
        after_remove = copy.deepcopy(merged)
        store.apply_op(after_remove, {"op": "remove_caption", "caption": first["caption"]}, {})
        restored = store.restore_revision(after_remove, merged)
        self.assertEqual(len(restored["captions"]["cues"]), 2)

    def test_srt_parse_format_and_marked_range_clipping(self):
        raw_srt = (
            "\ufeff1\r\n"
            "00:00:00,500 --> 00:00:02,000\r\n"
            "<i>Hello</i> world\r\n"
            "Line two\r\n\r\n"
            "2\r\n"
            "00:00:02.500 --> 00:00:04.000\r\n"
            "<b>Second</b> cue\r\n"
        )
        cues = captions.parse_srt(raw_srt, fps=24)
        self.assertEqual(len(cues), 2)
        self.assertEqual((cues[0]["start"], cues[0]["end"], cues[0]["text"]), (12, 48, "Hello world\nLine two"))
        self.assertEqual((cues[1]["start"], cues[1]["end"], cues[1]["text"]), (60, 96, "Second cue"))

        # Clip & rebase to marked range [24, 72) (duration 48 frames = 2.0s):
        # cue 1 [12, 48) -> [0, 24), cue 2 [60, 96) -> [36, 48)
        clipped = captions.clip_cues(cues, 24, 72)
        self.assertEqual([(c["start"], c["end"]) for c in clipped], [(0, 24), (36, 48)])

        range_srt = captions.format_srt(cues, fps=24, span=(24, 72))
        reparsed = captions.parse_srt(range_srt, fps=24)
        self.assertEqual([(c["start"], c["end"], c["text"]) for c in reparsed],
                         [(0, 24, "Hello world\nLine two"), (36, 48, "Second cue")])

        project = _sample_project(96)
        project["captions"] = captions.clean_captions({"cues": cues})
        sliced = store.slice_project(project, 24, 72)
        self.assertEqual([(c["start"], c["end"]) for c in sliced["captions"]["cues"]], [(0, 24), (36, 48)])
        self.assertEqual(store.export_plan(project, span={"from": 24, "to": 72})["captions"], 2)
        self.assertEqual(store.export_plan(project, span={"from": 48, "to": 60})["captions"], 0)

        with self.assertRaises(ValueError):
            captions.parse_srt("not valid srt content")

    def test_whisper_optional_status_and_mocked_backends(self):
        # Neither backend installed -> clear hint, no download/import attempt
        with mock.patch.object(captions, "_has_module", return_value=False):
            status = captions.whisper_status()
            self.assertFalse(status["available"])
            self.assertIsNone(status["backend"])
            self.assertIn("faster-whisper", status["install_hint"])
            self.assertIn("openai-whisper", status["install_hint"])
            with self.assertRaises(captions.WhisperUnavailableError):
                captions.transcribe_audio("/tmp/nonexistent.wav")

        # Mocked faster-whisper backend with long word-timestamp segment & range offset
        fake_words = [
            types.SimpleNamespace(word="This", start=0.0, end=0.2),
            types.SimpleNamespace(word="is", start=0.2, end=0.4),
            types.SimpleNamespace(word="a", start=0.4, end=0.5),
            types.SimpleNamespace(word="much", start=0.5, end=0.8),
            types.SimpleNamespace(word="longer", start=0.8, end=1.1),
            types.SimpleNamespace(word="spoken", start=1.1, end=1.5),
            types.SimpleNamespace(word="sentence", start=1.5, end=1.9),
            types.SimpleNamespace(word="that", start=1.9, end=2.2),
            types.SimpleNamespace(word="wraps", start=2.2, end=2.6),
            types.SimpleNamespace(word="across", start=2.6, end=3.0),
            types.SimpleNamespace(word="multiple", start=3.0, end=3.4),
            types.SimpleNamespace(word="caption", start=3.4, end=3.8),
            types.SimpleNamespace(word="cards", start=3.8, end=4.2),
            types.SimpleNamespace(word="cleanly", start=4.2, end=4.6),
            types.SimpleNamespace(word="without", start=4.6, end=5.0),
            types.SimpleNamespace(word="overflowing", start=5.0, end=5.5),
        ]
        full_text = " ".join(w.word for w in fake_words)

        class _FakeFasterModel:
            def __init__(self, model_name, device="cpu", compute_type="int8"):
                self.model_name = model_name

            def transcribe(self, audio_path, language=None, word_timestamps=True, vad_filter=True):
                seg = types.SimpleNamespace(start=0.0, end=5.5, text=full_text, words=fake_words)
                return [seg], types.SimpleNamespace(language=language or "en")

        fake_fw = types.ModuleType("faster_whisper")
        fake_fw.WhisperModel = _FakeFasterModel
        with mock.patch.object(captions, "_has_module", side_effect=lambda name: name == "faster_whisper"), \
                mock.patch.dict(sys.modules, {"faster_whisper": fake_fw}):
            res = captions.transcribe_audio("/tmp/cut.wav", model_size="tiny", language="en", fps=24, offset_frames=24)
            self.assertEqual(res["backend"], "faster-whisper")
            self.assertGreaterEqual(len(res["cues"]), 2)
            self.assertEqual(res["cues"][0]["start"], 24)
            for a, b in zip(res["cues"], res["cues"][1:]):
                self.assertLessEqual(a["end"], b["start"])

        # Mocked openai-whisper backend
        class _FakeOpenAIModel:
            def transcribe(self, audio_path, language=None, word_timestamps=True):
                return {"language": "en", "segments": [{"start": 0.5, "end": 1.5, "text": "Hello from whisper"}]}

        fake_ow = types.ModuleType("whisper")
        fake_ow.load_model = lambda name, device="cpu": _FakeOpenAIModel()
        with mock.patch.object(captions, "_has_module", side_effect=lambda name: name == "whisper"), \
                mock.patch.dict(sys.modules, {"whisper": fake_ow}):
            res = captions.transcribe_audio("/tmp/cut.wav", model_size="base", fps=24)
            self.assertEqual(res["backend"], "openai-whisper")
            self.assertEqual(len(res["cues"]), 1)
            self.assertEqual((res["cues"][0]["start"], res["cues"][0]["end"], res["cues"][0]["text"]),
                             (12, 36, "Hello from whisper"))

    def test_eleven_presets_and_range_fragment_preservation(self):
        self.assertEqual(len(captions.STYLE_PRESETS), 11)
        self.assertEqual(len(captions.preset_list()), 11)
        self.assertIn("download stock Whisper weights", captions.WHISPER_DOWNLOAD_NOTE)

        existing = [
            {"id": "cap_before", "start": 0, "end": 10, "text": "Before"},
            {"id": "cap_head", "start": 12, "end": 30, "text": "Crosses start"},
            {"id": "cap_span", "start": 15, "end": 65, "text": "Spans whole range"},
            {"id": "cap_inside", "start": 25, "end": 40, "text": "Fully inside"},
            {"id": "cap_tail", "start": 42, "end": 70, "text": "Crosses end"},
            {"id": "cap_after", "start": 72, "end": 90, "text": "After"},
        ]
        incoming = [
            {"id": "cap_new1", "start": 18, "end": 38, "text": "Fresh 1"},
            {"id": "cap_new2", "start": 40, "end": 55, "text": "Fresh 2"},
        ]
        # Replace marked range [20, 50):
        # - cap_before [0,10) untouched
        # - cap_head [12,30) -> head fragment [12,20)
        # - cap_span [15,65) -> head [15,20) AND tail [50,65) with distinct IDs
        # - cap_inside [25,40) -> dropped
        # - cap_tail [42,70) -> tail fragment [50,70)
        # - cap_after [72,90) untouched
        # - incoming clamped cleanly into [20, 50): [20,38), [40,50)
        merged = captions.replace_cues_in_range(existing, incoming, 20, 50)
        summary = [(c["start"], c["end"], c["text"]) for c in merged]
        self.assertEqual(summary, [
            (0, 10, "Before"),
            (12, 20, "Crosses start"),
            (15, 20, "Spans whole range"),
            (20, 38, "Fresh 1"),
            (40, 50, "Fresh 2"),
            (50, 65, "Spans whole range"),
            (50, 70, "Crosses end"),
            (72, 90, "After"),
        ])
        ids = [c["id"] for c in merged]
        self.assertEqual(len(ids), len(set(ids)), "split fragments must keep unique cue IDs")


@unittest.skipUnless(_have_pil(), "needs Pillow")
class CaptionsRenderAndArchiveTest(unittest.TestCase):
    def test_all_presets_render_across_aspect_ratios_and_missing_font_falls_back(self):
        for preset_id in captions.STYLE_PRESETS:
            for size in ((640, 360), (360, 640), (512, 512)):
                for position in captions.POSITIONS:
                    with self.subTest(preset=preset_id, size=size, position=position):
                        img = captions.render_cue_image(
                            ["Caption preview line one", "Second line wraps nicely"],
                            size[0], size[1],
                            {"preset": preset_id, "position": position, "size": 1.0, "margin": 0.08},
                            font_path="/nonexistent/missing.ttf",
                        )
                        self.assertEqual(img.size, size)
                        self.assertEqual(img.mode, "RGBA")
                        # Alpha channel must contain visible drawn pixels.
                        alpha_extrema = img.getchannel("A").getextrema()
                        self.assertGreater(alpha_extrema[1], 100)

    def test_custom_font_survives_archive_pack_unpack_and_retarget_at_all_levels(self):
        ttf = _find_any_ttf()
        if not ttf:
            self.skipTest("no system .ttf/.otf font found for archive round-trip test")
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = os.path.join(tmp, "orig")
            assets_dir = os.path.join(proj_dir, "assets")
            os.makedirs(assets_dir, exist_ok=True)
            font_name = "custom_caption.ttf"
            font_dest = os.path.join(assets_dir, font_name)
            shutil.copyfile(ttf, font_dest)
            captions.validate_font_file(font_dest)

            project = _sample_project()
            project["clips"][0]["takes"][0]["subfolder"] = f"{store.ROOT}/orig/clips"
            project["captions"] = captions.clean_captions({
                "style": {
                    "preset": "classic",
                    "font": {"file": font_name, "subfolder": f"{store.ROOT}/orig/assets", "name": "DemoFont.ttf"},
                },
                "cues": [{"start": 0, "end": 24, "text": "Archived font"}],
            })

            for keep in archive.LEVELS:
                with self.subTest(keep=keep):
                    zip_path = os.path.join(tmp, f"proj_{keep}.zip")
                    manifest = archive.pack(proj_dir, store.ROOT, "orig", project, keep, zip_path)
                    self.assertEqual(manifest["outside"], [])
                    unpack_dir = os.path.join(tmp, f"opened_{keep}")
                    _, loaded = archive.unpack(zip_path, unpack_dir)
                    retargeted = store.retarget(loaded, "orig", "renamed")
                    self.assertEqual(retargeted["captions"]["style"]["font"]["subfolder"], f"{store.ROOT}/renamed/assets")
                    self.assertTrue(os.path.isfile(os.path.join(unpack_dir, "assets", font_name)))


@unittest.skipUnless(_have_ffmpeg() and _have_pil(), "needs FFmpeg and Pillow")
class CaptionsRealFfmpegTest(unittest.TestCase):
    def test_burn_in_export_full_timeline_marked_range_and_toggle_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip_path = os.path.join(tmp, "clip.mp4")
            _make_synthetic_clip(clip_path, width=320, height=180, seconds=4, color="blue")

            project = _sample_project(96)
            project["captions"] = captions.clean_captions({
                "enabled": True,
                "burn_in": True,
                "style": {"preset": "box", "position": "bottom", "size": 1.3, "margin": 0.08},
                "cues": [
                    {"id": "cap_1", "start": 24, "end": 48, "text": "FIRST CUE VISIBLE"},
                    {"id": "cap_2", "start": 60, "end": 84, "text": "SECOND CUE VISIBLE"},
                ],
            })

            # 1) Full timeline burn-in
            full_work = os.path.join(tmp, "work_full")
            overlay_full = captions.prepare_export_overlay(
                project["captions"], 96, 320, 180, full_work, fps=store.FPS
            )
            self.assertIsNotNone(overlay_full)
            out_full = os.path.join(tmp, "full.mp4")
            args_full = store.export_command(project, {"c1": clip_path}, out_full, caption_overlay=overlay_full)
            subprocess.run(media.command(args_full), capture_output=True, check=True)
            self.assertEqual(_count_frames(out_full), 96)

            self.assertLess(_non_blue_pixels_in_bottom_half(_decode_rgb_frame(out_full, 10, 320, 180), 320, 180), 20)
            self.assertGreater(_non_blue_pixels_in_bottom_half(_decode_rgb_frame(out_full, 36, 320, 180), 320, 180), 500)
            self.assertLess(_non_blue_pixels_in_bottom_half(_decode_rgb_frame(out_full, 54, 320, 180), 320, 180), 20)
            self.assertGreater(_non_blue_pixels_in_bottom_half(_decode_rgb_frame(out_full, 72, 320, 180), 320, 180), 500)

            # 2) Marked range [36, 72) (36 frames): cue 1 -> [0, 12), gap -> [12, 24), cue 2 -> [24, 36)
            span = {"from": 36, "to": 72}
            range_work = os.path.join(tmp, "work_range")
            overlay_range = captions.prepare_export_overlay(
                project["captions"], 36, 320, 180, range_work, fps=store.FPS, span=(36, 72)
            )
            self.assertIsNotNone(overlay_range)
            out_range = os.path.join(tmp, "range.mp4")
            args_range = store.export_command(
                project, {"c1": clip_path}, out_range, span=span, caption_overlay=overlay_range
            )
            subprocess.run(media.command(args_range), capture_output=True, check=True)
            self.assertEqual(_count_frames(out_range), 36)

            self.assertGreater(_non_blue_pixels_in_bottom_half(_decode_rgb_frame(out_range, 6, 320, 180), 320, 180), 500)
            self.assertLess(_non_blue_pixels_in_bottom_half(_decode_rgb_frame(out_range, 18, 320, 180), 320, 180), 20)
            self.assertGreater(_non_blue_pixels_in_bottom_half(_decode_rgb_frame(out_range, 30, 320, 180), 320, 180), 500)

            # 3) Burn-in toggled off -> returns None and leaves frame clean
            self.assertIsNone(captions.prepare_export_overlay(
                project["captions"], 96, 320, 180, os.path.join(tmp, "work_off"), fps=store.FPS, burn_in=False
            ))

    def test_cut_audio_extraction_matches_full_and_marked_range_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip_path = os.path.join(tmp, "clip.mp4")
            _make_synthetic_clip(clip_path, width=160, height=90, seconds=3, color="black", freq=660)
            project = _sample_project(72)

            full_wav = os.path.join(tmp, "full.wav")
            cmd_full = captions.build_cut_audio_command(store, project, {"c1": clip_path}, full_wav)
            subprocess.run(media.command(cmd_full), capture_output=True, check=True)
            with wave.open(full_wav, "rb") as wf:
                self.assertEqual((wf.getnchannels(), wf.getframerate()), (1, 16000))
                self.assertAlmostEqual(wf.getnframes() / 16000.0, 3.0, delta=0.1)

            range_wav = os.path.join(tmp, "range.wav")
            cmd_range = captions.build_cut_audio_command(
                store, project, {"c1": clip_path}, range_wav, span={"from": 24, "to": 60}
            )
            subprocess.run(media.command(cmd_range), capture_output=True, check=True)
            with wave.open(range_wav, "rb") as wf:
                self.assertEqual((wf.getnchannels(), wf.getframerate()), (1, 16000))
                self.assertAlmostEqual(wf.getnframes() / 16000.0, 1.5, delta=0.1)


@unittest.skipUnless(_have_ffmpeg() and _have_pil(), "needs FFmpeg and Pillow")
class CaptionsApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.models_dir = os.path.join(self.tmp.name, "models")
        self.output_dir = os.path.join(self.tmp.name, "output")
        os.makedirs(self.models_dir, exist_ok=True)
        os.makedirs(self.output_dir, exist_ok=True)
        self.api = _load_editor_api(self.models_dir, self.output_dir)
        self.api.broadcast = lambda *a, **kw: None

        self.folder = "demo"
        proj_dir = os.path.join(self.output_dir, store.ROOT, self.folder)
        clips_dir = os.path.join(proj_dir, "clips")
        os.makedirs(clips_dir, exist_ok=True)
        clip_path = os.path.join(clips_dir, "clip.mp4")
        _make_synthetic_clip(clip_path, width=320, height=180, seconds=3, color="blue")

        project = _sample_project(72)
        project["clips"][0]["takes"][0]["subfolder"] = f"{store.ROOT}/{self.folder}/clips"
        self.api.write_project(self.folder, project)

    def test_status_import_export_srt_font_whisper_and_video_export_routes(self):
        async def run_flow():
            # 1) Status
            with mock.patch.object(captions, "_has_module", return_value=False):
                resp = await self.api.captions_status(_FakeRequest())
                body = json.loads(resp.text)
                self.assertFalse(body["whisper"]["available"])
                self.assertEqual(len(body["presets"]), 11)
                self.assertIn("download stock Whisper weights", body["whisper"]["download_note"])

                # Generate without Whisper returns 400 with install hint
                gen_fail = await self.api.generate_captions(_FakeRequest(
                    match_info={"name": self.folder}, json_body={"model": "base"}
                ))
                self.assertEqual(gen_fail.status, 400)
                self.assertIn("faster-whisper", json.loads(gen_fail.text)["error"])

            # 2) Import SRT via JSON + revision bump
            srt_payload = "1\n00:00:00,500 --> 00:00:01,500\nImported cue\n\n2\n00:00:02,000 --> 00:00:02,750\nSecond cue\n"
            imp = await self.api.import_captions(_FakeRequest(
                match_info={"name": self.folder}, json_body={"srt": srt_payload}
            ))
            self.assertEqual(imp.status, 200)
            imp_body = json.loads(imp.text)
            self.assertEqual(imp_body["count"], 2)
            self.assertEqual(imp_body["revision"], 1)

            # 3) Export SRT (whole + marked range)
            exp_all = await self.api.export_captions_srt(_FakeRequest(match_info={"name": self.folder}))
            self.assertEqual(exp_all.status, 200)
            self.assertIn("Imported cue", exp_all.text)
            self.assertIn("Second cue", exp_all.text)

            exp_rng = await self.api.export_captions_srt(_FakeRequest(
                match_info={"name": self.folder}, query={"from": "24", "to": "60"}
            ))
            self.assertEqual(exp_rng.status, 200)
            self.assertIn("00:00:00,000 --> 00:00:00,500", exp_rng.text)
            self.assertIn("00:00:01,000 --> 00:00:01,500", exp_rng.text)

            # 4) Reject corrupt font upload, accept valid font upload
            bad_font = await self.api.upload_caption_font(_FakeRequest(
                match_info={"name": self.folder},
                post_data={"file": _FakeFilePart("bad.ttf", b"not a real font")},
            ))
            self.assertEqual(bad_font.status, 400)

            ttf = _find_any_ttf()
            if ttf:
                with open(ttf, "rb") as fh:
                    ttf_bytes = fh.read()
                good_font = await self.api.upload_caption_font(_FakeRequest(
                    match_info={"name": self.folder},
                    post_data={"file": _FakeFilePart("MyCustom.ttf", ttf_bytes)},
                ))
                self.assertEqual(good_font.status, 200)
                font_body = json.loads(good_font.text)
                self.assertEqual(font_body["font"]["name"], "MyCustom.ttf")

            # 5) Mocked Whisper generate on marked range replaces only cues inside range
            with mock.patch.object(captions, "whisper_status", return_value={
                "available": True, "backend": "faster-whisper", "models": list(captions.WHISPER_MODELS),
                "default_model": "base", "device": "cpu", "install_hint": "",
            }), mock.patch.object(captions, "transcribe_audio", return_value={
                "cues": [{"id": "cap_gen1", "start": 48, "end": 66, "text": "Whisper generated"}],
                "backend": "faster-whisper", "model": "base", "language": "en",
            }):
                gen_ok = await self.api.generate_captions(_FakeRequest(
                    match_info={"name": self.folder},
                    json_body={"model": "base", "range": {"from": 48, "to": 72}},
                ))
                self.assertEqual(gen_ok.status, 200)
                gen_body = json.loads(gen_ok.text)
                texts = [c["text"] for c in gen_body["project"]["captions"]["cues"]]
                self.assertIn("Imported cue", texts)
                self.assertIn("Whisper generated", texts)
                self.assertNotIn("Second cue", texts)

            # 6) Export plan + actual MP4 burn-in export + temp cleanup
            plan_resp = await self.api.export(_FakeRequest(
                match_info={"name": self.folder}, json_body={"plan": True}
            ))
            plan_body = json.loads(plan_resp.text)
            self.assertEqual(plan_body["plan"]["captions"], 2)
            self.assertTrue(plan_body["plan"]["captions_burn_in"])

            export_resp = await self.api.export(_FakeRequest(
                match_info={"name": self.folder},
                json_body={"scale": 1.0, "quality": "high", "captions": True},
            ))
            self.assertEqual(export_resp.status, 200)
            export_body = json.loads(export_resp.text)
            exports_dir = os.path.join(self.output_dir, store.ROOT, self.folder, "exports")
            self.assertTrue(os.path.isfile(os.path.join(exports_dir, export_body["filename"])))
            # Temporary .captions_* folder must be cleaned up.
            self.assertFalse([n for n in os.listdir(exports_dir) if n.startswith(".captions_")])

        asyncio.run(run_flow())

    def test_whisper_rejects_stale_cut_or_cue_edits_and_preserves_range_fragments(self):
        async def run_flow():
            # Seed cues that cross the marked range [24, 48):
            # - [12, 36) crosses start -> preserves [12, 24)
            # - [18, 60) spans across -> preserves [18, 24) and [48, 60)
            # - [30, 42) inside -> replaced
            # - [40, 66) crosses end -> preserves [48, 66)
            data = self.api.read_project(self.folder)
            data["captions"] = captions.clean_captions({
                "style": {"preset": "classic"},
                "cues": [
                    {"id": "cap_h", "start": 12, "end": 36, "text": "Head cross"},
                    {"id": "cap_s", "start": 18, "end": 60, "text": "Full span"},
                    {"id": "cap_i", "start": 30, "end": 42, "text": "Inside"},
                    {"id": "cap_t", "start": 40, "end": 66, "text": "Tail cross"},
                ],
            })
            self.api.commit(self.folder, data, "seed")
            seeded_rev = data["revision"]

            fake_status = {
                "available": True, "backend": "faster-whisper", "models": list(captions.WHISPER_MODELS),
                "default_model": "base", "device": "cpu", "download_note": captions.WHISPER_DOWNLOAD_NOTE, "install_hint": "",
            }

            # 1) Concurrent cue edit while Whisper is running -> rejected with 409, edits preserved.
            def mutate_cue_mid_run(*_a, **_kw):
                cur = self.api.read_project(self.folder)
                cur["captions"]["cues"][0]["text"] = "User edited mid-run"
                self.api.commit(self.folder, cur, "edit")
                return {"cues": [{"id": "cap_w1", "start": 24, "end": 48, "text": "Stale result"}],
                        "backend": "faster-whisper", "model": "base", "language": "en"}

            with mock.patch.object(captions, "whisper_status", return_value=fake_status), \
                    mock.patch.object(captions, "transcribe_audio", side_effect=mutate_cue_mid_run):
                resp = await self.api.generate_captions(_FakeRequest(
                    match_info={"name": self.folder},
                    json_body={"model": "base", "range": {"from": 24, "to": 48}, "base_revision": seeded_rev},
                ))
                self.assertEqual(resp.status, 409)
                self.assertTrue(json.loads(resp.text)["stale"])
                after = self.api.read_project(self.folder)
                self.assertEqual(after["captions"]["cues"][0]["text"], "User edited mid-run")
                self.assertNotIn("Stale result", [c["text"] for c in after["captions"]["cues"]])

            # 2) Stale base_revision rejected immediately without invoking transcribe_audio.
            with mock.patch.object(captions, "whisper_status", return_value=fake_status), \
                    mock.patch.object(captions, "transcribe_audio", side_effect=AssertionError("must not run")):
                resp = await self.api.generate_captions(_FakeRequest(
                    match_info={"name": self.folder},
                    json_body={"model": "base", "base_revision": seeded_rev},
                ))
                self.assertEqual(resp.status, 409)
                self.assertTrue(json.loads(resp.text)["stale"])

            # 3) Concurrent cut trim while Whisper is running -> rejected with 409.
            def mutate_cut_mid_run(*_a, **_kw):
                cur = self.api.read_project(self.folder)
                cur["timeline"][0]["out"] = 68
                self.api.commit(self.folder, cur, "edit")
                return {"cues": [{"id": "cap_w2", "start": 24, "end": 48, "text": "Stale cut result"}],
                        "backend": "faster-whisper", "model": "base", "language": "en"}

            with mock.patch.object(captions, "whisper_status", return_value=fake_status), \
                    mock.patch.object(captions, "transcribe_audio", side_effect=mutate_cut_mid_run):
                resp = await self.api.generate_captions(_FakeRequest(
                    match_info={"name": self.folder},
                    json_body={"model": "base", "range": {"from": 24, "to": 48}},
                ))
                self.assertEqual(resp.status, 409)
                self.assertTrue(json.loads(resp.text)["stale"])
                after = self.api.read_project(self.folder)
                self.assertEqual(after["timeline"][0]["out"], 68)
                self.assertNotIn("Stale cut result", [c["text"] for c in after["captions"]["cues"]])

            # 4) Concurrent style-only change succeeds and marked-range replacement preserves outside fragments.
            def mutate_style_only_mid_run(*_a, **_kw):
                cur = self.api.read_project(self.folder)
                cur["captions"]["style"]["preset"] = "paper"
                self.api.commit(self.folder, cur, "edit")
                return {"cues": [{"id": "cap_w3", "start": 24, "end": 48, "text": "Fresh range"}],
                        "backend": "faster-whisper", "model": "base", "language": "en"}

            with mock.patch.object(captions, "whisper_status", return_value=fake_status), \
                    mock.patch.object(captions, "transcribe_audio", side_effect=mutate_style_only_mid_run):
                resp = await self.api.generate_captions(_FakeRequest(
                    match_info={"name": self.folder},
                    json_body={"model": "base", "range": {"from": 24, "to": 48}},
                ))
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.text)
                self.assertEqual(body["project"]["captions"]["style"]["preset"], "paper")
                got = [(c["start"], c["end"], c["text"]) for c in body["project"]["captions"]["cues"]]
                self.assertEqual(got, [
                    (12, 24, "User edited mid-run"),
                    (18, 24, "Full span"),
                    (24, 48, "Fresh range"),
                    (48, 60, "Full span"),
                    (48, 66, "Tail cross"),
                ])

        asyncio.run(run_flow())


if __name__ == "__main__":
    unittest.main()
