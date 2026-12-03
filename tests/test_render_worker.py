import copy
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

import holds
import render_worker

try:
    import project as store
except ImportError:
    store = None


def _base_draft_graph(project="demo", prefix="c1a2b3c4_t5d6e7f8", *, editor_aliases=False, with_hold=True, with_preview=True):
    def ct(name):
        return ("H3Editor" + name[2:]) if (editor_aliases and name.startswith("H3")) else name

    graph = {
        "1": {"class_type": ct("H3HyperFlowLoader"), "inputs": {"unet_name": "h3.safetensors", "weights_in": "auto"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen.safetensors", "type": "minimax", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "vae.safetensors"}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": "audio_vae.safetensors"}},
        "5": {"class_type": "MiniMaxH3SigmaShift", "inputs": {"model": ["1", 0], "shift_video": 12.0, "shift_audio": 3.0}},
        "10": {
            "class_type": ct("H3Take"),
            "inputs": {
                "clip": ["2", 0], "vae": ["3", 0], "audio_vae": ["4", 0],
                "prompt": "A harbor scene mentioning h3take_projects/demo/clips/ignored.mp4 in text.",
                "width": 640, "height": 352, "length": 124,
            },
        },
        "11": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "12": {"class_type": ct("H3HyperFlowSigmas"), "inputs": {"model": ["5", 0], "steps": 6}},
        "13": {"class_type": "BasicGuider", "inputs": {"model": ["9", 0] if with_preview else ["5", 0], "conditioning": ["10", 0]}},
        "14": {"class_type": "RandomNoise", "inputs": {"noise_seed": 42}},
        "15": {
            "class_type": "SamplerCustomAdvanced",
            "inputs": {"noise": ["14", 0], "guider": ["13", 0], "sampler": ["11", 0], "sigmas": ["12", 0], "latent_image": ["10", 1]},
        },
        "16": {"class_type": "VAEDecode", "inputs": {"samples": ["15", 0], "vae": ["3", 0]}},
        "17": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["15", 0], "vae": ["4", 0]}},
        "18": {"class_type": "CreateVideo", "inputs": {"images": ["16", 0], "fps": 24.0, "audio": ["17", 0]}},
        "19": {
            "class_type": "SaveVideo",
            "inputs": {"video": ["18", 0], "filename_prefix": f"h3take_projects/{project}/clips/{prefix}", "format": "auto", "codec": "auto"},
        },
    }
    if with_preview:
        graph["9"] = {
            "class_type": ct("H3LivePreview"),
            "inputs": {"model": ["5", 0], "audio_vae": ["4", 0], "folder": f"h3take_projects/{project}/preview"},
        }
    if with_hold:
        graph["20"] = {
            "class_type": ct("H3SaveHold"),
            "inputs": {"latent": ["15", 0], "file": f"h3take_projects/{project}/clips/{prefix}{holds.HOLD_SUFFIX}"},
        }
    return graph


class RenderWorkerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.local_root = self.tmp / "local_output"
        self.worker_root = self.tmp / "worker_output"
        self.local_root.mkdir()
        self.worker_root.mkdir()
        self.project = "demo"
        self.assets = self.local_root / "h3take_projects" / self.project / "assets"
        self.clips = self.local_root / "h3take_projects" / self.project / "clips"
        self.assets.mkdir(parents=True)
        self.clips.mkdir(parents=True)

    def _token(self):
        return uuid.uuid4().hex

    def test_stage_collect_discard_with_aliases_dedup_and_companion_holds(self):
        (self.assets / "hero.png").write_bytes(b"PNG-HERO")
        (self.assets / "voice.wav").write_bytes(b"WAV-VOICE")
        (self.clips / "c0000001_t0000001_00001_.mp4").write_bytes(b"MP4-SRC")
        (self.clips / "c0000001_t0000001.hold.safetensors").write_bytes(b"HOLD-SRC")
        (self.clips / "c0000002_t0000002_00001__edit.mp4").write_bytes(b"MP4-DRAFT")
        (self.clips / "c0000002_t0000002.hold.safetensors").write_bytes(b"HOLD-DRAFT")

        graph = _base_draft_graph(self.project, "c1a2b3c4_t5d6e7f8", editor_aliases=True)
        graph["40"] = {"class_type": "H3EditorLoadStill", "inputs": {"file": "h3take_projects/demo/assets/hero.png"}}
        graph["41"] = {"class_type": "H3LoadStill", "inputs": {"file": "h3take_projects\\demo\\assets\\hero.png"}}
        graph["60"] = {"class_type": "H3EditorLoadSound", "inputs": {"file": "h3take_projects/demo/assets/voice.wav", "start": 0.0, "seconds": 10.0}}
        graph["6"] = {"class_type": "H3EditorLoadClip", "inputs": {"file": "h3take_projects/demo/clips/c0000001_t0000001_00001_.mp4", "first": 0, "last": 39}}
        graph["7"] = {"class_type": "H3LoadClip", "inputs": {"file": "h3take_projects/demo/clips/c0000001_t0000001_00001_.mp4", "first": 39, "last": 78, "reference_only": True}}
        graph["15"] = {"class_type": "H3EditorLoadTake", "inputs": {"file": "h3take_projects/demo/clips/c0000002_t0000002_00001__edit.mp4"}}

        original = copy.deepcopy(graph)
        token = self._token()
        staged, media = render_worker.stage_graph(graph, str(self.local_root), self.worker_root, token)

        self.assertEqual(graph, original)
        media = json.loads(json.dumps(media))
        self.assertEqual(media, {"token": token, "project": "demo", "take": "c1a2b3c4_t5d6e7f8", "hold": True, "save_node": "19"})

        self.assertEqual(staged["40"]["inputs"]["file"], f"h3take_worker/{token}/in/assets/hero.png")
        self.assertEqual(staged["41"]["inputs"]["file"], f"h3take_worker/{token}/in/assets/hero.png")
        self.assertEqual(staged["6"]["inputs"]["file"], f"h3take_worker/{token}/in/clips/c0000001_t0000001_00001_.mp4")
        self.assertEqual(staged["7"]["inputs"]["file"], f"h3take_worker/{token}/in/clips/c0000001_t0000001_00001_.mp4")
        self.assertEqual(staged["15"]["inputs"]["file"], f"h3take_worker/{token}/in/clips/c0000002_t0000002_00001__edit.mp4")
        self.assertEqual(staged["60"]["inputs"]["file"], f"h3take_worker/{token}/in/assets/voice.wav")
        self.assertEqual(staged["9"]["inputs"]["folder"], f"h3take_worker/{token}/preview")
        self.assertEqual(staged["19"]["inputs"]["filename_prefix"], f"h3take_worker/{token}/out/clips/c1a2b3c4_t5d6e7f8")
        self.assertEqual(staged["20"]["inputs"]["file"], f"h3take_worker/{token}/out/clips/c1a2b3c4_t5d6e7f8.hold.safetensors")

        worker_in = self.worker_root / "h3take_worker" / token / "in"
        self.assertEqual((worker_in / "assets" / "hero.png").read_bytes(), b"PNG-HERO")
        self.assertEqual((worker_in / "assets" / "voice.wav").read_bytes(), b"WAV-VOICE")
        self.assertEqual((worker_in / "clips" / "c0000001_t0000001_00001_.mp4").read_bytes(), b"MP4-SRC")
        self.assertEqual((worker_in / "clips" / "c0000001_t0000001.hold.safetensors").read_bytes(), b"HOLD-SRC")
        self.assertEqual((worker_in / "clips" / "c0000002_t0000002_00001__edit.mp4").read_bytes(), b"MP4-DRAFT")
        self.assertEqual((worker_in / "clips" / "c0000002_t0000002.hold.safetensors").read_bytes(), b"HOLD-DRAFT")
        self.assertEqual(
            holds.hold_path(str(worker_in / "clips" / "c0000002_t0000002_00001__edit.mp4")),
            str(worker_in / "clips" / "c0000002_t0000002.hold.safetensors"),
        )

        worker_out = self.worker_root / "h3take_worker" / token / "out" / "clips"
        (worker_out / "c1a2b3c4_t5d6e7f8.hold.safetensors").write_bytes(b"NEW-HOLD")
        (worker_out / "c1a2b3c4_t5d6e7f8_00001_.mp4").write_bytes(b"NEW-VIDEO")
        saved = {"filename": "c1a2b3c4_t5d6e7f8_00001_.mp4", "subfolder": f"h3take_worker/{token}/out/clips", "type": "output"}
        history = {"status": {"status_str": "success", "messages": []}, "outputs": {"19": {"images": [saved], "animated": [True]}}}

        local_desc = render_worker.collect_media(media, self.local_root, self.worker_root, saved, history)
        self.assertEqual(local_desc, {"filename": "c1a2b3c4_t5d6e7f8_00001_.mp4", "subfolder": "h3take_projects/demo/clips", "type": "output"})
        self.assertEqual((self.clips / "c1a2b3c4_t5d6e7f8.hold.safetensors").read_bytes(), b"NEW-HOLD")
        self.assertEqual((self.clips / "c1a2b3c4_t5d6e7f8_00001_.mp4").read_bytes(), b"NEW-VIDEO")
        self.assertTrue((self.worker_root / "h3take_worker" / token).is_dir())

        render_worker.discard_media(media, self.worker_root)
        self.assertFalse((self.worker_root / "h3take_worker" / token).exists())
        render_worker.discard_media(media, self.worker_root)

    def test_collect_copies_hold_first_and_final_video_last(self):
        token = self._token()
        _, media = render_worker.stage_graph(_base_draft_graph(self.project, "c1_t2"), self.local_root, self.worker_root, token)
        worker_out = self.worker_root / "h3take_worker" / token / "out" / "clips"
        (worker_out / "c1_t2.hold.safetensors").write_bytes(b"HOLD")
        (worker_out / "c1_t2_00001_.mp4").write_bytes(b"VIDEO")
        saved = {"filename": "c1_t2_00001_.mp4", "subfolder": f"h3take_worker/{token}/out/clips", "type": "output"}

        replaced, real_replace = [], os.replace
        with mock.patch("render_worker.os.replace", side_effect=lambda s, d: (replaced.append(Path(d).name), real_replace(s, d))[1]):
            render_worker.collect_media(media, self.local_root, self.worker_root, saved)
        self.assertEqual(replaced, ["c1_t2.hold.safetensors", "c1_t2_00001_.mp4"])

    def test_collect_atomic_failure_and_missing_hold_leave_no_video(self):
        token = self._token()
        _, media = render_worker.stage_graph(_base_draft_graph(self.project, "c1_t3"), self.local_root, self.worker_root, token)
        worker_out = self.worker_root / "h3take_worker" / token / "out" / "clips"
        (worker_out / "c1_t3_00001_.mp4").write_bytes(b"VIDEO")
        saved = {"filename": "c1_t3_00001_.mp4", "subfolder": f"h3take_worker/{token}/out/clips", "type": "output"}

        with self.assertRaises(FileNotFoundError):
            render_worker.collect_media(media, self.local_root, self.worker_root, saved)
        self.assertFalse((self.clips / "c1_t3_00001_.mp4").exists())

        (worker_out / "c1_t3.hold.safetensors").write_bytes(b"HOLD")
        with mock.patch("render_worker.shutil.copyfileobj", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                render_worker.collect_media(media, self.local_root, self.worker_root, saved)
        self.assertFalse((self.clips / "c1_t3_00001_.mp4").exists())
        self.assertEqual(list(self.clips.glob("*.tmp")), [])

    def test_seed_hunt_isolation_and_optional_vs_required_holds(self):
        (self.assets / "ref.png").write_bytes(b"REF")
        (self.clips / "footage.mp4").write_bytes(b"FOOTAGE")
        (self.clips / "c9_t9_00001_.mp4").write_bytes(b"CLIP")
        (self.clips / "c9_t9.hold.safetensors").write_bytes(b"HOLD")

        t0, t1 = self._token(), self._token()
        g0 = _base_draft_graph(self.project, "c100_t200")
        g0["50"] = {"class_type": "H3LoadStill", "inputs": {"file": "h3take_projects/demo/assets/ref.png"}}
        g0["6"] = {"class_type": "H3LoadClip", "inputs": {"file": "h3take_projects/demo/clips/footage.mp4", "first": 0, "last": 24}}
        g1 = _base_draft_graph(self.project, "c100_t201", with_hold=False)
        g1["213"] = {"class_type": "H3LoadClip", "inputs": {"file": "h3take_projects/demo/clips/c9_t9_00001_.mp4", "first": 0, "last": 48, "reference_only": True}}

        _, m0 = render_worker.stage_graph(g0, self.local_root, self.worker_root, t0)
        _, m1 = render_worker.stage_graph(g1, self.local_root, self.worker_root, t1)
        self.assertFalse((self.worker_root / "h3take_worker" / t1 / "in" / "clips" / "c9_t9.hold.safetensors").exists())

        (self.worker_root / "h3take_worker" / t0 / "out" / "clips" / "c100_t200.hold.safetensors").write_bytes(b"H0")
        (self.worker_root / "h3take_worker" / t0 / "out" / "clips" / "c100_t200_00001_.mp4").write_bytes(b"V0")
        (self.worker_root / "h3take_worker" / t1 / "out" / "clips" / "c100_t201_00001_.mp4").write_bytes(b"V1")

        render_worker.collect_media(m0, self.local_root, self.worker_root, {"filename": "c100_t200_00001_.mp4", "subfolder": f"h3take_worker/{t0}/out/clips", "type": "output"})
        render_worker.discard_media(m0, self.worker_root)
        self.assertFalse((self.worker_root / "h3take_worker" / t0).exists())
        self.assertTrue((self.worker_root / "h3take_worker" / t1).is_dir())

        render_worker.collect_media(m1, self.local_root, self.worker_root, {"filename": "c100_t201_00001_.mp4", "subfolder": f"h3take_worker/{t1}/out/clips", "type": "output"})
        render_worker.discard_media(m1, self.worker_root)
        self.assertEqual((self.clips / "c100_t200_00001_.mp4").read_bytes(), b"V0")
        self.assertEqual((self.clips / "c100_t201_00001_.mp4").read_bytes(), b"V1")

        # H3LoadTake requires companion .hold.safetensors.
        take_g = _base_draft_graph(self.project, "c1_t6", with_hold=False)
        take_g["15"] = {"class_type": "H3LoadTake", "inputs": {"file": "h3take_projects/demo/clips/footage.mp4"}}
        t_miss = self._token()
        with self.assertRaises(FileNotFoundError):
            render_worker.stage_graph(take_g, self.local_root, self.worker_root, t_miss)
        self.assertFalse((self.worker_root / "h3take_worker" / t_miss).exists())

    def test_rejects_unsupported_graphs_and_non_project_paths(self):
        (self.assets / "char.png").write_bytes(b"CHAR")
        (self.clips / "src.mp4").write_bytes(b"SRC")
        other = self.local_root / "h3take_projects" / "other" / "assets"
        other.mkdir(parents=True)
        (other / "p.png").write_bytes(b"OTHER")

        bad_graphs = []
        g = _base_draft_graph(self.project, "c1_t1"); del g["19"]; bad_graphs.append(("no_save", g))
        g = _base_draft_graph(self.project, "c1_t1"); g["190"] = copy.deepcopy(g["19"]); bad_graphs.append(("two_saves", g))
        for cls in ("H3GatedSDPose", "H3EditorGatedSDPose", "H3IsolateCharacter", "H3TrackSubjectMask", "H3SpriteSheet", "H3EditorSpriteSheet", "H3VOSR2Video"):
            g = _base_draft_graph(self.project, "c1_t1")
            g["240"] = {"class_type": cls, "inputs": {"images": ["16", 0], "source_file": "h3take_projects/demo/clips/src.mp4"}}
            bad_graphs.append((cls, g))
        for cls, inp in (
            ("SaveImage", {"images": ["16", 0], "filename_prefix": "h3take_projects/demo/props/p1"}),
            ("LoadImage", {"image": "foo.png"}),
            ("CustomNode", {"model": ["1", 0], "custom_path": "/etc/passwd"}),
            ("CustomRef", {"model": ["1", 0], "blob": "h3take_projects/demo/assets/char.png"}),
        ):
            g = _base_draft_graph(self.project, "c1_t1"); g["300"] = {"class_type": cls, "inputs": inp}; bad_graphs.append((cls, g))

        g = _base_draft_graph(self.project, "c1_t1"); g["40"] = {"class_type": "H3LoadStill", "inputs": {"file": ["10", 0]}}; bad_graphs.append(("linked_file", g))
        g = _base_draft_graph(self.project, "c1_t1"); g["20"]["inputs"]["file"] = "h3take_projects/demo/clips/other.hold.safetensors"; bad_graphs.append(("bad_hold", g))
        g = _base_draft_graph(self.project, "c1_t1", with_hold=False); g["9"]["inputs"]["folder"] = "h3take_projects/other/preview"; bad_graphs.append(("bad_preview", g))
        bad_graphs.append(("ext_prefix", _base_draft_graph(self.project, "c1_t1.mp4", with_hold=False)))
        bad_graphs.append(("trailing_us", _base_draft_graph(self.project, "c1_t1_", with_hold=False)))

        for ref in (
            "loose.png",
            "h3take_projects/other/assets/p.png",
            "h3take_projects/_cast/files/c.png",
            "h3take_projects/demo/history/000001.json",
            "h3take_projects/demo/assets/sub/n.png",
            "h3take_projects/demo/assets/../clips/src.mp4",
            "/etc/passwd",
            "h3take_projects/demo/assets/.hidden.png",
            "h3take_projects/demo/assets/temp.tmp",
            "h3take_projects/demo/clips/c1_t1.hold.safetensors",
        ):
            g = _base_draft_graph(self.project, "c1_t1")
            g["40"] = {"class_type": "H3LoadStill", "inputs": {"file": ref}}
            bad_graphs.append((f"ref:{ref}", g))

        for label, bad in bad_graphs:
            with self.subTest(case=label):
                tok = self._token()
                with self.assertRaises(render_worker.UnsupportedGraph):
                    render_worker.stage_graph(bad, self.local_root, self.worker_root, tok)
                self.assertFalse((self.worker_root / "h3take_worker" / tok).exists())

    def test_validates_tokens_roots_symlinks_and_partial_cleanup(self):
        secret = self.tmp / "secret.bin"
        secret.write_bytes(b"SECRET")
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_bytes(b"KEEP")

        graph = _base_draft_graph(self.project, "c1_t1")
        for bad_tok in ("", "short", "A" * 32, str(uuid.uuid4()), "../" + "a" * 29):
            with self.assertRaises(ValueError):
                render_worker.stage_graph(graph, self.local_root, self.worker_root, bad_tok)

        with self.assertRaises(ValueError):
            render_worker.stage_graph(graph, self.local_root, self.local_root, self._token())
        inside_proj = self.local_root / "h3take_projects" / "nested_worker"
        inside_proj.mkdir(parents=True)
        with self.assertRaises(ValueError):
            render_worker.stage_graph(graph, self.local_root, inside_proj, self._token())

        # Symlinked root with trailing slash
        sym_worker = self.tmp / "sym_worker"
        os.symlink(self.worker_root, sym_worker)
        with self.assertRaises(ValueError):
            render_worker.stage_graph(graph, self.local_root, str(sym_worker) + "/", self._token())

        # Symlinked input file & companion hold
        os.symlink(secret, self.assets / "link.png")
        g_in = _base_draft_graph(self.project, "c1_t1")
        g_in["40"] = {"class_type": "H3LoadStill", "inputs": {"file": "h3take_projects/demo/assets/link.png"}}
        with self.assertRaises(render_worker.UnsupportedGraph):
            render_worker.stage_graph(g_in, self.local_root, self.worker_root, self._token())

        (self.clips / "c8_t8_00001_.mp4").write_bytes(b"MP4")
        os.symlink(secret, self.clips / "c8_t8.hold.safetensors")
        g_h = _base_draft_graph(self.project, "c1_t1")
        g_h["6"] = {"class_type": "H3LoadClip", "inputs": {"file": "h3take_projects/demo/clips/c8_t8_00001_.mp4", "first": 0, "last": 10}}
        with self.assertRaises(render_worker.UnsupportedGraph):
            render_worker.stage_graph(g_h, self.local_root, self.worker_root, self._token())

        # Symlinked worker output video and symlinked local destination file
        tok = self._token()
        _, media = render_worker.stage_graph(_base_draft_graph(self.project, "c1_t9", with_hold=False), self.local_root, self.worker_root, tok)
        wout = self.worker_root / "h3take_worker" / tok / "out" / "clips"
        os.symlink(secret, wout / "c1_t9_00001_.mp4")
        with self.assertRaises(ValueError):
            render_worker.collect_media(media, self.local_root, self.worker_root, {"filename": "c1_t9_00001_.mp4", "subfolder": f"h3take_worker/{tok}/out/clips", "type": "output"})

        (wout / "c1_t9_00001_.mp4").unlink()
        (wout / "c1_t9_00001_.mp4").write_bytes(b"REAL")
        os.symlink(secret, self.clips / "c1_t9_00001_.mp4")
        with self.assertRaises(ValueError):
            render_worker.collect_media(media, self.local_root, self.worker_root, {"filename": "c1_t9_00001_.mp4", "subfolder": f"h3take_worker/{tok}/out/clips", "type": "output"})
        self.assertEqual(secret.read_bytes(), b"SECRET")

        # Symlinked discard target is refused and preserved
        t_sym = self._token()
        os.symlink(outside, self.worker_root / "h3take_worker" / t_sym)
        with self.assertRaises(ValueError):
            render_worker.discard_media({"token": t_sym}, self.worker_root)
        self.assertEqual((outside / "keep.txt").read_bytes(), b"KEEP")

        # Duplicate token collision and partial staging cleanup on copy failure
        with self.assertRaises(FileExistsError):
            render_worker.stage_graph(graph, self.local_root, self.worker_root, tok)

        (self.assets / "a.png").write_bytes(b"A")
        (self.assets / "b.png").write_bytes(b"B")
        g_two = _base_draft_graph(self.project, "c1_t11")
        g_two["40"] = {"class_type": "H3LoadStill", "inputs": {"file": "h3take_projects/demo/assets/a.png"}}
        g_two["41"] = {"class_type": "H3LoadStill", "inputs": {"file": "h3take_projects/demo/assets/b.png"}}
        t_fail, calls, real_copy = self._token(), 0, render_worker._copy_atomic

        def fail_second(src, dst, **kw):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("boom")
            return real_copy(src, dst, **kw)

        with mock.patch("render_worker._copy_atomic", side_effect=fail_second):
            with self.assertRaises(OSError):
                render_worker.stage_graph(g_two, self.local_root, self.worker_root, t_fail)
        self.assertFalse((self.worker_root / "h3take_worker" / t_fail).exists())

    def test_collect_rejects_bad_saved_descriptor_and_history(self):
        tok = self._token()
        _, media = render_worker.stage_graph(_base_draft_graph(self.project, "c1_t10", with_hold=False), self.local_root, self.worker_root, tok)
        wout = self.worker_root / "h3take_worker" / tok / "out" / "clips"
        (wout / "c1_t10_00001_.mp4").write_bytes(b"VIDEO")
        good = {"filename": "c1_t10_00001_.mp4", "subfolder": f"h3take_worker/{tok}/out/clips", "type": "output"}

        for bad in (
            dict(good, subfolder="h3take_projects/demo/clips"),
            dict(good, type="temp"),
            dict(good, filename="other_00001_.mp4"),
        ):
            with self.assertRaises(ValueError):
                render_worker.collect_media(media, self.local_root, self.worker_root, bad)

        for bad_hist in (
            {"status": {"status_str": "error"}, "outputs": {"19": {"videos": [good]}}},
            {"outputs": {"19": {"videos": [good]}, "25": {"images": [{"filename": "x.png", "subfolder": "", "type": "output"}]}}},
            {"outputs": {}},
        ):
            with self.assertRaises(ValueError):
                render_worker.collect_media(media, self.local_root, self.worker_root, good, history_entry=bad_hist)

        # Valid history with "videos" key and no "status" key succeeds.
        res = render_worker.collect_media(media, self.local_root, self.worker_root, good, history_entry={"outputs": {"19": {"videos": [good]}}})
        self.assertEqual(res["subfolder"], "h3take_projects/demo/clips")

    @unittest.skipIf(store is None, "needs project.py runtime dependencies")
    def test_actual_planned_draft_final_and_seed_hunt_graphs_stage_cleanly(self):
        (self.assets / "cast.png").write_bytes(b"CAST-PNG")
        (self.assets / "voice.wav").write_bytes(b"VOICE-WAV")
        available = {
            "unet": ["minimax_h3_hyperflow_ref2va.safetensors", "minimax_h3_hyperflow_fl2va.safetensors"],
            "clip": ["qwen_3_4b.safetensors"],
            "vae": ["minimax_h3_vae.safetensors", "minimax_h3_audio_vae.safetensors"],
            "latent_upscaler": ["minimax_h3_latent_upscaler.safetensors"],
            "loras": [],
            "refmods": [],
        }
        proj = store.new_project("Demo")
        proj["cast"] = [{
            "id": "p1", "name": "Hero", "file": "cast.png", "subfolder": "h3take_projects/demo/assets",
            "voice": {"file": "voice.wav", "subfolder": "h3take_projects/demo/assets"},
        }]
        clip, _ = store.add_clip(proj, {"name": "Shot 1", "action": "Hero smiles at the camera.", "cast": ["p1"], "speaker": "Hero", "dialogue": "Hello there."})

        _, draft_graph = store.plan_render(proj, "demo", clip["id"], "draft", seed=7, available=available)
        _, final_graph = store.plan_render(proj, "demo", clip["id"], "final", seed=8, available=available)
        hunt_plans = store.plan_seed_hunt(proj, "demo", clip["id"], 2, available=available)

        for g in (draft_graph, final_graph, *(pg for _, pg in hunt_plans)):
            tok = self._token()
            staged, media = render_worker.stage_graph(g, self.local_root, self.worker_root, tok)
            self.assertEqual(media["project"], "demo")
            self.assertTrue(staged["19"]["inputs"]["filename_prefix"].startswith(f"h3take_worker/{tok}/out/clips/"))
            render_worker.discard_media(media, self.worker_root)


if __name__ == "__main__":
    unittest.main()
