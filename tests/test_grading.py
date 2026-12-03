"""Regression, API, archive, and synthetic-video FFmpeg tests for post-render color grading."""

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
import zipfile
from unittest import mock

import numpy as np
from PIL import Image

import archive
import grading
import project as store

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _make_3d_cube_bytes(*, size=2, title="Test 3D LUT", transform=None):
    """Build a valid Adobe 3D .cube file in standard R-fastest order."""
    lines = ['TITLE "%s"' % title, "LUT_3D_SIZE %d" % size]
    denom = float(size - 1)
    for b_i in range(size):
        b = b_i / denom
        for g_i in range(size):
            g = g_i / denom
            for r_i in range(size):
                r = r_i / denom
                if transform:
                    rr, gg, bb = transform(r, g, b)
                else:
                    rr, gg, bb = r, g, b
                lines.append("%.6f %.6f %.6f" % (rr, gg, bb))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _make_1d_cube_bytes(*, size=4, title="Test 1D LUT"):
    lines = ['TITLE "%s"' % title, "LUT_1D_SIZE %d" % size]
    for i in range(size):
        t = i / float(size - 1)
        # Warm 1D shift: boost red slightly, suppress blue.
        lines.append("%.6f %.6f %.6f" % (min(1.0, t * 1.15), t, t * 0.6))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _load_editor_api(models_dir, output_dir):
    pkg_name = "_h3_grade_test_pkg"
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

    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(REPO_ROOT)]
    patched = {
        "folder_paths": folder_paths,
        "nodes": comfy_nodes,
        pkg_name: pkg,
        f"{pkg_name}.project": store,
        f"{pkg_name}.grading": grading,
        f"{pkg_name}.archive": archive,
    }
    for sub in ("fetch", "cuts", "listen", "lips", "scene", "detail", "media", "vosr2", "looks", "patches", "policy"):
        patched[f"{pkg_name}.{sub}"] = importlib.import_module(sub)

    with mock.patch.dict(sys.modules, patched):
        spec = importlib.util.spec_from_file_location(f"{pkg_name}.editor_api", REPO_ROOT / "editor_api.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[f"{pkg_name}.editor_api"] = mod
        spec.loader.exec_module(mod)
    mod.broadcast = lambda *a, **k: None
    return mod


class _FakePart:
    def __init__(self, name, data, filename=None):
        self.name = name
        self.filename = filename
        self._buf = io.BytesIO(data if isinstance(data, bytes) else str(data).encode("utf-8"))

    async def read_chunk(self, size=65536):
        return self._buf.read(size)

    async def text(self):
        return self._buf.read().decode("utf-8")


class _FakeMultipart:
    def __init__(self, parts):
        self._iter = iter(parts)

    async def next(self):
        return next(self._iter, None)


class _FakeRequest:
    def __init__(self, *, match_info=None, body=None, query=None, parts=None):
        self.match_info = match_info or {}
        self._body = body
        self.can_read_body = body is not None
        self.query = query or {}
        self._parts = parts

    async def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    async def multipart(self):
        if self._parts is None:
            raise ValueError("not multipart")
        return _FakeMultipart(self._parts)


def _decode_first_frame_rgb(video_path):
    ffmpeg = shutil.which("ffmpeg")
    raw = subprocess.check_output([
        ffmpeg, "-loglevel", "error", "-i", video_path,
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ])
    # Caller knows width/height from synthetic generator (160x96).
    return np.frombuffer(raw, dtype=np.uint8).reshape((96, 160, 3))


def _decode_frame_at_rgb(video_path, frame_idx, width=160, height=96):
    ffmpeg = shutil.which("ffmpeg")
    raw = subprocess.check_output([
        ffmpeg, "-loglevel", "error", "-i", video_path,
        "-vf", "select=eq(n\\,%d)" % frame_idx, "-vframes", "1",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ])
    return np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 3))


class GradingModelAndValidationTest(unittest.TestCase):
    def test_old_project_and_neutral_grade_keep_exact_export_graph(self):
        proj = store.new_project("legacy")
        clip, _ = store.add_clip(proj, {"action": "Shot."})
        store.accept_take(proj, clip["id"], {"id": "t1", "quality": "draft", "file": "a.mp4", "size": [160, 96], "frames": 24})
        base_args = store.export_command(proj, {clip["id"]: "a.mp4"}, "out.mp4")
        base_plan = store.export_plan(proj)
        self.assertNotIn("grade", base_plan)

        # Explicitly neutral grade produces identical export command and plan.
        proj["grade"] = grading.default_grade()
        self.assertEqual(store.export_command(proj, {clip["id"]: "a.mp4"}, "out.mp4"), base_args)
        self.assertEqual(store.export_plan(proj), base_plan)

        # Disabled non-neutral grade also passes through untouched.
        proj["grade"]["enabled"] = False
        proj["grade"]["exposure"] = 1.25
        proj["grade"]["grain"] = 0.5
        self.assertEqual(store.export_command(proj, {clip["id"]: "a.mp4"}, "out.mp4"), base_args)
        self.assertEqual(store.export_plan(proj), base_plan)

        # Active LUT with strength 0 and neutral sliders also passes through untouched.
        proj["grade"] = {
            "enabled": True,
            "lut_id": "lut_deadbeef",
            "lut_strength": 0.0,
            "luts": [{"id": "lut_deadbeef", "name": "Warm", "file": "lut_deadbeef.cube",
                      "subfolder": "h3take_projects/legacy/luts", "kind": "3d", "size": 2}],
        }
        self.assertEqual(store.export_command(proj, {clip["id"]: "a.mp4"}, "out.mp4"), base_args)
        self.assertEqual(store.export_plan(proj), base_plan)

    def test_clean_grade_validation_and_persistence(self):
        self.assertIsNone(grading.clean_grade(None))
        self.assertIsNone(grading.clean_grade(grading.default_grade()))

        cleaned = grading.clean_grade({"exposure": 0.5, "saturation": -0.25, "grain": 0.3, "grain_size": "coarse"})
        self.assertEqual(cleaned["exposure"], 0.5)
        self.assertEqual(cleaned["saturation"], -0.25)
        self.assertEqual(cleaned["grain"], 0.3)
        self.assertEqual(cleaned["grain_size"], "coarse")
        self.assertTrue(grading.is_active(cleaned))

        for bad in (
            "not a dict",
            {"unknown_key": 1},
            {"exposure": 9.9},
            {"exposure": True},
            {"exposure": float("nan")},
            {"contrast": -1.5},
            {"grain": -0.1},
            {"grain_size": "huge"},
            {"enabled": "yes"},
            {"lut_id": "lut_missing"},
            {"luts": [{"id": "bad", "name": "X", "file": "x.cube", "subfolder": "a/b", "kind": "3d", "size": 2}]},
            {"luts": [{"id": "lut_1234", "name": "X", "file": "../evil.cube", "subfolder": "a/b", "kind": "3d", "size": 2}]},
            {"luts": [{"id": "lut_1234", "name": "X", "file": "x.txt", "subfolder": "a/b", "kind": "3d", "size": 2}]},
            {"luts": [{"id": "lut_1234", "name": "X", "file": "x.cube", "subfolder": "a/../b", "kind": "3d", "size": 2}]},
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                grading.clean_grade(bad)

        # set_project and merge_editor_save persist and clean grade settings.
        proj = store.new_project("persist")
        store.set_project(proj, {"grade": {"exposure": 0.4, "vignette": 0.25}})
        self.assertEqual(proj["grade"]["exposure"], 0.4)
        self.assertEqual(proj["grade"]["vignette"], 0.25)

        edited = json.loads(json.dumps(proj))
        edited["grade"]["contrast"] = 0.2
        merged = store.merge_editor_save(proj, edited, proj)
        self.assertEqual(merged["grade"]["contrast"], 0.2)
        self.assertEqual(merged["grade"]["exposure"], 0.4)

        # Resetting back to all defaults with no LUTs removes the grade key cleanly.
        reset = json.loads(json.dumps(merged))
        reset["grade"] = grading.default_grade()
        merged_reset = store.merge_editor_save(merged, reset, merged)
        self.assertNotIn("grade", merged_reset)

    def test_parse_cube_lut_valid_and_invalid(self):
        lut3d = _make_3d_cube_bytes(size=4, title="Kodak Test")
        parsed3d = grading.parse_cube_lut(b"\xef\xbb\xbf" + lut3d)
        self.assertEqual(parsed3d["kind"], "3d")
        self.assertEqual(parsed3d["size"], 4)
        self.assertEqual(parsed3d["title"], "Kodak Test")
        self.assertEqual(parsed3d["entries"], 64)

        lut1d = _make_1d_cube_bytes(size=4, title="Warm 1D")
        parsed1d = grading.parse_cube_lut(lut1d)
        self.assertEqual(parsed1d["kind"], "1d")
        self.assertEqual(parsed1d["size"], 4)
        self.assertEqual(parsed1d["entries"], 4)

        invalid_cases = [
            b"",
            b"\x00\x01\x02binary",
            b"\xff\xfeinvalid_utf8",
            b"TITLE \"No size\"\n0.0 0.0 0.0\n",
            b"LUT_3D_SIZE 2\n0.0 0.0 0.0\n",  # too few rows (1 instead of 8)
            b"LUT_3D_SIZE 2\nLUT_1D_SIZE 2\n0 0 0\n1 1 1\n",  # both sizes
            b"LUT_3D_SIZE 1\n0 0 0\n",  # size < 2
            b"LUT_3D_SIZE 2\nDOMAIN_MIN 1 1 1\nDOMAIN_MAX 0 0 0\n" + b"0 0 0\n" * 8,
            b"LUT_3D_SIZE 2\nnan 0 0\n" + b"0 0 0\n" * 7,
            b"LUT_3D_SIZE 2\n0 0\n" + b"0 0 0\n" * 7,
        ]
        for bad in invalid_cases:
            with self.assertRaises(ValueError, msg=repr(bad[:40])):
                grading.parse_cube_lut(bad)

    def test_archive_pack_unpack_and_retarget_preserve_grade_and_lut_across_all_levels(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = os.path.join(tmp, "orig")
            os.makedirs(os.path.join(proj_dir, "luts"), exist_ok=True)
            os.makedirs(os.path.join(proj_dir, "preview"), exist_ok=True)
            lut_bytes = _make_3d_cube_bytes(size=2, title="Archive LUT")
            with open(os.path.join(proj_dir, "luts", "lut_abcd1234.cube"), "wb") as f:
                f.write(lut_bytes)
            # Preview files must never enter project archives.
            with open(os.path.join(proj_dir, "preview", "grade_123456.png"), "wb") as f:
                f.write(b"png")

            data = store.new_project("Orig")
            data["grade"] = grading.clean_grade({
                "enabled": True,
                "exposure": 0.35,
                "grain": 0.25,
                "lut_id": "lut_abcd1234",
                "lut_strength": 0.8,
                "luts": [{
                    "id": "lut_abcd1234",
                    "name": "Archive LUT",
                    "file": "lut_abcd1234.cube",
                    "subfolder": "%s/orig/luts" % store.ROOT,
                    "kind": "3d",
                    "size": 2,
                    "title": "Archive LUT",
                }],
            })

            for level in archive.LEVELS:
                zip_path = os.path.join(tmp, "out_%s.zip" % level)
                archive.pack(proj_dir, store.ROOT, "orig", data, level, zip_path)
                with zipfile.ZipFile(zip_path) as zf:
                    names = zf.namelist()
                    self.assertIn("files/luts/lut_abcd1234.cube", names)
                    self.assertFalse(any("preview/" in n for n in names))
                unpack_dir = os.path.join(tmp, "unpacked_%s" % level)
                _, unpacked = archive.unpack(zip_path, unpack_dir)
                self.assertTrue(os.path.isfile(os.path.join(unpack_dir, "luts", "lut_abcd1234.cube")))
                retargeted = store.retarget(unpacked, "orig", "renamed_copy")
                self.assertEqual(retargeted["grade"]["luts"][0]["subfolder"], "%s/renamed_copy/luts" % store.ROOT)
                self.assertEqual(retargeted["grade"]["exposure"], 0.35)
                self.assertEqual(retargeted["grade"]["lut_id"], "lut_abcd1234")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class GradingSyntheticVideoAndApiTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.models_dir = os.path.join(self.tmp.name, "models")
        self.output_dir = os.path.join(self.tmp.name, "output")
        os.makedirs(self.models_dir, exist_ok=True)
        os.makedirs(self.output_dir, exist_ok=True)
        self.api = _load_editor_api(self.models_dir, self.output_dir)
        self.ffmpeg = shutil.which("ffmpeg")

        # Create a real project folder with two synthetic clips:
        # clip A: neutral mid-gray (128, 128, 128) for exact brightness/temp/grain/vignette checks
        # clip B: saturated red/green/blue vertical stripes for saturation & LUT checks
        self.folder = "grade_demo"
        self.proj_dir = os.path.join(self.output_dir, store.ROOT, self.folder)
        self.clips_dir = os.path.join(self.proj_dir, "clips")
        os.makedirs(self.clips_dir, exist_ok=True)

        self.gray_path = os.path.join(self.clips_dir, "gray.mp4")
        subprocess.run([
            self.ffmpeg, "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=0x808080:s=160x96:r=24:d=1",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1",
            "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", "-c:a", "aac",
            self.gray_path,
        ], check=True)

        self.color_path = os.path.join(self.clips_dir, "color.mp4")
        subprocess.run([
            self.ffmpeg, "-y", "-v", "error",
            "-f", "lavfi", "-i",
            "color=c=0xd03030:s=160x96:r=24:d=1,"
            "drawbox=x=54:y=0:w=52:h=96:c=0x30c040:t=fill,"
            "drawbox=x=106:y=0:w=54:h=96:c=0x3050d0:t=fill",
            "-f", "lavfi", "-i", "sine=f=440:r=48000:d=1",
            "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", "-c:a", "aac",
            self.color_path,
        ], check=True)

        proj = store.new_project("Grade Demo")
        self.clip_gray, _ = store.add_clip(proj, {"action": "Gray plate"})
        store.accept_take(proj, self.clip_gray["id"], {
            "id": "tg", "quality": "draft", "file": "gray.mp4",
            "subfolder": "%s/%s/clips" % (store.ROOT, self.folder), "size": [160, 96], "frames": 24,
        })
        self.clip_color, _ = store.add_clip(proj, {"action": "Color bars"})
        store.accept_take(proj, self.clip_color["id"], {
            "id": "tc", "quality": "draft", "file": "color.mp4",
            "subfolder": "%s/%s/clips" % (store.ROOT, self.folder), "size": [160, 96], "frames": 24,
        })
        self.api.commit(self.folder, proj, "create")

    def tearDown(self):
        self.tmp.cleanup()

    def _run_export_file(self, project_data, out_name, *, span=None, lut_path=None):
        out_path = os.path.join(self.tmp.name, out_name)
        paths = {self.clip_gray["id"]: self.gray_path, self.clip_color["id"]: self.color_path}
        args = store.export_command(project_data, paths, out_path, quality="best", span=span, lut_path=lut_path)
        subprocess.run(args, check=True, timeout=30)
        return out_path

    async def test_picture_adjustments_lut_grain_and_vignette_measurably_transform_video(self):
        proj = self.api.read_project(self.folder)
        raw_mp4 = self._run_export_file(proj, "raw.mp4")
        raw_gray = _decode_frame_at_rgb(raw_mp4, 4)
        raw_color = _decode_frame_at_rgb(raw_mp4, 28)

        # 1. Exposure +1.0 EV brightens mid-gray; -1.0 EV darkens mid-gray.
        bright_proj = json.loads(json.dumps(proj))
        bright_proj["grade"] = grading.clean_grade({"exposure": 1.0})
        bright_gray = _decode_frame_at_rgb(self._run_export_file(bright_proj, "bright.mp4"), 4)
        self.assertGreater(float(bright_gray.mean()), float(raw_gray.mean()) + 30.0)

        dark_proj = json.loads(json.dumps(proj))
        dark_proj["grade"] = grading.clean_grade({"exposure": -1.0})
        dark_gray = _decode_frame_at_rgb(self._run_export_file(dark_proj, "dark.mp4"), 4)
        self.assertLess(float(dark_gray.mean()), float(raw_gray.mean()) - 30.0)

        # 2. Temperature +0.8 warms (R > B); -0.8 cools (B > R).
        warm_proj = json.loads(json.dumps(proj))
        warm_proj["grade"] = grading.clean_grade({"temperature": 0.8})
        warm_gray = _decode_frame_at_rgb(self._run_export_file(warm_proj, "warm.mp4"), 4)
        self.assertGreater(float(warm_gray[:, :, 0].mean()), float(warm_gray[:, :, 2].mean()) + 20.0)

        cool_proj = json.loads(json.dumps(proj))
        cool_proj["grade"] = grading.clean_grade({"temperature": -0.8})
        cool_gray = _decode_frame_at_rgb(self._run_export_file(cool_proj, "cool.mp4"), 4)
        self.assertGreater(float(cool_gray[:, :, 2].mean()), float(cool_gray[:, :, 0].mean()) + 20.0)

        # 3. Saturation -1.0 removes color completely from saturated RGB bars.
        bw_proj = json.loads(json.dumps(proj))
        bw_proj["grade"] = grading.clean_grade({"saturation": -1.0})
        bw_color = _decode_frame_at_rgb(self._run_export_file(bw_proj, "bw.mp4"), 28)
        raw_chroma = float(np.abs(raw_color[:, :, 0].astype(float) - raw_color[:, :, 2].astype(float)).mean())
        bw_chroma = float(np.abs(bw_color[:, :, 0].astype(float) - bw_color[:, :, 2].astype(float)).mean())
        self.assertGreater(raw_chroma, 40.0)
        self.assertLess(bw_chroma, 3.0)

        # 4. Film grain increases spatial variance and frame-to-frame temporal grain while keeping mean luma close.
        grain_proj = json.loads(json.dumps(proj))
        grain_proj["grade"] = grading.clean_grade({"grain": 0.65, "grain_size": "medium"})
        grain_mp4 = self._run_export_file(grain_proj, "grain.mp4")
        grain_f4 = _decode_frame_at_rgb(grain_mp4, 4)
        grain_f5 = _decode_frame_at_rgb(grain_mp4, 5)
        self.assertLess(float(raw_gray.std()), 2.0)
        self.assertGreater(float(grain_f4.std()), 4.5)
        self.assertGreater(float(np.abs(grain_f4.astype(float) - grain_f5.astype(float)).mean()), 2.0)
        self.assertLess(abs(float(grain_f4.mean()) - float(raw_gray.mean())), 8.0)

        # 4b. Contrast, gamma, tint, highlights/shadows, vibrance, and sharpen execute cleanly and alter pixels.
        combo_proj = json.loads(json.dumps(proj))
        combo_proj["grade"] = grading.clean_grade({
            "contrast": 0.5, "gamma": 0.4, "tint": 0.6, "highlights": -0.3, "shadows": 0.3,
            "vibrance": 0.6, "sharpen": 0.7,
        })
        combo_color = _decode_frame_at_rgb(self._run_export_file(combo_proj, "combo.mp4"), 28)
        self.assertGreater(float(np.abs(combo_color.astype(float) - raw_color.astype(float)).mean()), 15.0)

        # 5. Vignette darkens corners relative to center.
        vig_proj = json.loads(json.dumps(proj))
        vig_proj["grade"] = grading.clean_grade({"vignette": 0.85})
        vig_gray = _decode_frame_at_rgb(self._run_export_file(vig_proj, "vig.mp4"), 4)
        center = float(vig_gray[36:60, 60:100].mean())
        corner = float(vig_gray[0:12, 0:12].mean())
        self.assertGreater(center - corner, 20.0)

        # 6. 3D .cube LUT (channel swap R <-> B) at 100% and 50% strength.
        lut_path = os.path.join(self.tmp.name, "swap_rb.cube")
        with open(lut_path, "wb") as f:
            f.write(_make_3d_cube_bytes(size=2, title="SwapRB", transform=lambda r, g, b: (b, g, r)))
        lut_entry = {
            "id": "lut_swap0001", "name": "SwapRB", "file": "lut_swap0001.cube",
            "subfolder": "%s/%s/luts" % (store.ROOT, self.folder), "kind": "3d", "size": 2,
        }
        lut_full_proj = json.loads(json.dumps(proj))
        lut_full_proj["grade"] = grading.clean_grade({"lut_id": "lut_swap0001", "lut_strength": 1.0, "luts": [lut_entry]})
        lut_full_frame = _decode_frame_at_rgb(self._run_export_file(lut_full_proj, "lut_full.mp4", lut_path=lut_path), 28)
        # Left stripe was red (high R, low B); after R<->B swap it must be blue (high B, low R).
        left_raw = raw_color[:, 10:40, :]
        left_swapped = lut_full_frame[:, 10:40, :]
        self.assertGreater(float(left_raw[:, :, 0].mean()), float(left_raw[:, :, 2].mean()) + 80.0)
        self.assertGreater(float(left_swapped[:, :, 2].mean()), float(left_swapped[:, :, 0].mean()) + 80.0)

        # Half-strength LUT blends midway between original red and swapped blue.
        lut_half_proj = json.loads(json.dumps(proj))
        lut_half_proj["grade"] = grading.clean_grade({"lut_id": "lut_swap0001", "lut_strength": 0.5, "luts": [lut_entry]})
        lut_half_frame = _decode_frame_at_rgb(self._run_export_file(lut_half_proj, "lut_half.mp4", lut_path=lut_path), 28)
        left_half = lut_half_frame[:, 10:40, :]
        self.assertLess(abs(float(left_half[:, :, 0].mean()) - float(left_half[:, :, 2].mean())), 20.0)

        # 7. 1D .cube LUT works end-to-end as well.
        lut1d_path = os.path.join(self.tmp.name, "warm_1d.cube")
        with open(lut1d_path, "wb") as f:
            f.write(_make_1d_cube_bytes(size=4, title="Warm1D"))
        lut1d_entry = {
            "id": "lut_one00001", "name": "Warm1D", "file": "lut_one00001.cube",
            "subfolder": "%s/%s/luts" % (store.ROOT, self.folder), "kind": "1d", "size": 4,
        }
        lut1d_proj = json.loads(json.dumps(proj))
        lut1d_proj["grade"] = grading.clean_grade({"lut_id": "lut_one00001", "lut_strength": 1.0, "luts": [lut1d_entry]})
        lut1d_frame = _decode_frame_at_rgb(self._run_export_file(lut1d_proj, "lut_1d.mp4", lut_path=lut1d_path), 4)
        self.assertGreater(float(lut1d_frame[:, :, 0].mean()), float(lut1d_frame[:, :, 2].mean()) + 35.0)

    async def test_lut_upload_delete_rendered_preview_and_export_pipeline_parity(self):
        # Reject invalid LUT upload (wrong extension and corrupt .cube) without modifying disk/project.
        bad_ext = _FakeRequest(
            match_info={"name": self.folder},
            parts=[_FakePart("file", b"not a cube", filename="bad.txt")],
        )
        res_bad_ext = await self.api.upload_grade_lut(bad_ext)
        self.assertEqual(res_bad_ext.status, 400)

        bad_cube = _FakeRequest(
            match_info={"name": self.folder},
            parts=[_FakePart("file", b"LUT_3D_SIZE 2\n0 0 0\n", filename="broken.cube")],
        )
        res_bad_cube = await self.api.upload_grade_lut(bad_cube)
        self.assertEqual(res_bad_cube.status, 400)
        self.assertNotIn("grade", self.api.read_project(self.folder))

        # Upload a valid 3D warm-teal LUT via the real API route.
        lut_bytes = _make_3d_cube_bytes(
            size=2,
            title="Amber Lift",
            transform=lambda r, g, b: (min(1.0, r * 1.0 + 0.12), g * 0.92, b * 0.72),
        )
        good_req = _FakeRequest(
            match_info={"name": self.folder},
            parts=[_FakePart("file", lut_bytes, filename="Amber Lift.cube")],
        )
        res_good = await self.api.upload_grade_lut(good_req)
        self.assertEqual(res_good.status, 200)
        uploaded = json.loads(res_good.text)
        lut_id = uploaded["lut"]["id"]
        lut_disk = os.path.join(self.proj_dir, "luts", uploaded["lut"]["file"])
        self.assertTrue(os.path.isfile(lut_disk))
        self.assertEqual(uploaded["grade"]["lut_id"], lut_id)

        # Persist combined adjustments + LUT (no random grain here so pixel parity is deterministic).
        data = self.api.read_project(self.folder)
        data["grade"].update({
            "exposure": 0.25,
            "contrast": 0.2,
            "temperature": 0.3,
            "lut_strength": 0.7,
            "vignette": 0.3,
        })
        data["captions"] = {
            "enabled": True, "burn_in": True, "style": {"preset": "box"},
            "cues": [{"id": "cap_1", "start": 25, "end": 32, "text": "Graded caption"}],
        }
        self.api.commit(self.folder, data, "edit")

        # 1. Final full timeline export via API route.
        res_full = await self.api.export(_FakeRequest(
            match_info={"name": self.folder},
            body={"scale": 1.0, "quality": "best", "name": "graded_full"},
        ))
        self.assertEqual(res_full.status, 200)
        full_info = json.loads(res_full.text)
        self.assertIn("LUT Amber Lift (70%)", full_info["plan"]["grade"])
        self.assertTrue(full_info["plan"]["captions_burn_in"])
        full_path = os.path.join(self.proj_dir, "exports", full_info["filename"])

        # 2. Marked-range export via API route (covering frame 28 inside clip_color).
        res_range = await self.api.export(_FakeRequest(
            match_info={"name": self.folder},
            body={"scale": 1.0, "quality": "best", "name": "graded_range", "range": {"from": 26, "to": 32}},
        ))
        self.assertEqual(res_range.status, 200)
        range_info = json.loads(res_range.text)
        range_path = os.path.join(self.proj_dir, "exports", range_info["filename"])

        # 3. Explicit rendered frame preview at frame 28 via API route (with compare=True).
        res_preview = await self.api.grade_preview(_FakeRequest(
            match_info={"name": self.folder},
            body={"mode": "frame", "frame": 28, "scale": 1.0, "compare": True},
        ))
        self.assertEqual(res_preview.status, 200)
        prev_info = json.loads(res_preview.text)
        self.assertTrue(prev_info["active"])
        self.assertIn("raw_filename", prev_info)
        prev_png = os.path.join(self.proj_dir, "preview", prev_info["filename"])
        raw_png = os.path.join(self.proj_dir, "preview", prev_info["raw_filename"])
        self.assertTrue(os.path.isfile(prev_png))
        self.assertTrue(os.path.isfile(raw_png))

        # 4. Explicit rendered clip preview covering range [26, 32) via API route.
        res_clip_prev = await self.api.grade_preview(_FakeRequest(
            match_info={"name": self.folder},
            body={"mode": "clip", "range": {"from": 26, "to": 32}, "scale": 1.0},
        ))
        self.assertEqual(res_clip_prev.status, 200)
        clip_prev_info = json.loads(res_clip_prev.text)
        clip_prev_mp4 = os.path.join(self.proj_dir, "preview", clip_prev_info["filename"])
        self.assertTrue(os.path.isfile(clip_prev_mp4))

        # Verify pixel parity across all 4 outputs at timeline frame 28 (offset 2 inside [26, 32))!
        full_f28 = _decode_frame_at_rgb(full_path, 28)
        range_f28 = _decode_frame_at_rgb(range_path, 2)
        clip_prev_f28 = _decode_frame_at_rgb(clip_prev_mp4, 2)
        preview_f28 = np.asarray(Image.open(prev_png).convert("RGB"))
        raw_f28 = np.asarray(Image.open(raw_png).convert("RGB"))

        # Graded preview differs markedly from raw ungraded preview.
        self.assertGreater(float(np.abs(preview_f28.astype(float) - raw_f28.astype(float)).mean()), 12.0)
        # Full export, marked-range export, rendered frame preview, and rendered clip preview match tightly.
        self.assertLess(float(np.abs(full_f28.astype(float) - range_f28.astype(float)).mean()), 2.0)
        self.assertLess(float(np.abs(full_f28.astype(float) - preview_f28.astype(float)).mean()), 3.0)
        self.assertLess(float(np.abs(range_f28.astype(float) - clip_prev_f28.astype(float)).mean()), 5.0)

        # Security check: tampered client luts path in preview body is ignored (uses saved project LUTs only).
        tampered = await self.api.grade_preview(_FakeRequest(
            match_info={"name": self.folder},
            body={
                "mode": "frame",
                "frame": 4,
                "grade": {
                    "enabled": True,
                    "lut_id": "lut_evil9999",
                    "lut_strength": 1.0,
                    "luts": [{"id": "lut_evil9999", "name": "Evil", "file": "evil.cube",
                              "subfolder": "../../etc", "kind": "3d", "size": 2}],
                },
            },
        ))
        self.assertEqual(tampered.status, 200)
        self.assertFalse(json.loads(tampered.text)["active"])

        # Source clip preview works when clip_id is explicitly specified.
        res_src = await self.api.grade_preview(_FakeRequest(
            match_info={"name": self.folder},
            body={"mode": "frame", "clip_id": self.clip_gray["id"], "frame": 2, "compare": True},
        ))
        self.assertEqual(res_src.status, 200)
        self.assertEqual(json.loads(res_src.text)["source"], "clip")

        # Delete the LUT via API route and verify disk + project cleanup.
        res_del = await self.api.delete_grade_lut(_FakeRequest(match_info={"name": self.folder, "lut_id": lut_id}))
        self.assertEqual(res_del.status, 200)
        self.assertFalse(os.path.exists(lut_disk))
        after = self.api.read_project(self.folder)
        self.assertIsNone(after["grade"]["lut_id"])
        self.assertEqual(after["grade"]["luts"], [])


if __name__ == "__main__":
    unittest.main()
