"""CPU graph tests, PyTorch node tests, archive/save tests, and synthetic FFmpeg media tests
for targeted Video Edit (region mask repaint, close-up crop repaint, and canvas outpaint)."""

import copy
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np
import scipy.ndimage  # preload C extensions before mock.patch.dict(sys.modules)

import archive
import motion_replace
import project as store
import video_edit

try:
    import torch
except ImportError:
    torch = None

HYPERFLOW = set(store.PROFILES["hyperflow"]["unet"] + store.PROFILES["hyperflow"]["unet_text"])
FINALS = {store.MODELS["latent_upscaler"], store.MODELS["lora"]}


def _load_editor_api_in_temp(tmp_dir):
    folder_paths = types.ModuleType("folder_paths")
    folder_paths.get_output_directory = lambda: tmp_dir
    folder_paths.get_input_directory = lambda: tmp_dir
    folder_paths.models_dir = tmp_dir
    folder_paths.get_folder_paths = lambda kind: [os.path.join(tmp_dir, kind)]
    folder_paths.get_filename_list = lambda kind: []

    server_mod = types.ModuleType("server")

    class _DummyRoutes:
        def get(self, *a, **k): return lambda f: f
        def post(self, *a, **k): return lambda f: f
        def put(self, *a, **k): return lambda f: f
        def delete(self, *a, **k): return lambda f: f

    class _DummyServer:
        routes = _DummyRoutes()
        loop = None
        prompt_queue = mock.MagicMock()

    server_mod.PromptServer = types.SimpleNamespace(instance=_DummyServer())

    pkg_name = "_h3_video_edit_testpkg"
    pkg_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [pkg_dir]
    stubs = {"folder_paths": folder_paths, "server": server_mod, pkg_name: pkg}
    with mock.patch.dict(sys.modules, stubs):
        api = importlib.import_module(pkg_name + ".editor_api")
    return api, stubs


class VideoEditGeometryAndValidationTest(unittest.TestCase):
    def test_clean_region_accepts_valid_and_rejects_invalid(self):
        reg = video_edit.clean_region({"x": 0.2, "y": 0.15, "w": 0.4, "h": 0.35, "feather": 12, "crop_repaint": True})
        self.assertEqual(reg, {"x": 0.2, "y": 0.15, "w": 0.4, "h": 0.35, "feather": 12.0, "crop_repaint": True})

        minimal = video_edit.clean_region({"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.5})
        self.assertEqual(minimal, {"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.5, "feather": 8.0})
        self.assertNotIn("crop_repaint", minimal)

        for bad in (
            {"x": 0.8, "y": 0.0, "w": 0.3, "h": 0.3},        # x + w > 1
            {"x": 0.0, "y": 0.0, "w": 0.005, "h": 0.5},      # w too small
            {"x": -0.1, "y": 0.0, "w": 0.5, "h": 0.5},       # negative x
            {"x": True, "y": 0.0, "w": 0.5, "h": 0.5},       # bool
            {"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.5, "feather": 100},
            {"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.5, "extra": 1},
            {"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.5, "crop_repaint": "yes"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                video_edit.clean_region(bad)

    def test_clean_outpaint_accepts_valid_and_rejects_invalid(self):
        op = video_edit.clean_outpaint({"left": 0.25, "right": 0.25, "top": 0.0, "bottom": 0.0, "feather": 6})
        self.assertEqual(op, {"left": 0.25, "right": 0.25, "top": 0.0, "bottom": 0.0, "feather": 6.0})

        for bad in (
            {"left": 0, "right": 0, "top": 0, "bottom": 0},      # no expansion
            {"left": 0.9, "right": 0.8, "top": 0, "bottom": 0},  # sum > 1.5
            {"left": 1.2, "right": 0, "top": 0, "bottom": 0},    # > 1.0
            {"left": -0.1, "right": 0.2, "top": 0, "bottom": 0},
            {"left": True, "right": 0.2},
            {"left": 0.2, "unknown": 0.1},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                video_edit.clean_outpaint(bad)

    def test_crop_repaint_box_contains_region_even_at_corners(self):
        for reg in (
            {"x": 0.0, "y": 0.0, "w": 0.08, "h": 0.10},
            {"x": 0.90, "y": 0.88, "w": 0.10, "h": 0.12},
            {"x": 0.44, "y": 0.22, "w": 0.12, "h": 0.16},
        ):
            with self.subTest(reg=reg):
                box = video_edit.crop_repaint_box(reg, 1280, 720)
                cx0, cy0, cx1, cy1 = box["crop_box"]
                rx0, ry0, rx1, ry1 = video_edit.region_pixel_bounds(reg, 1280, 720)
                self.assertLessEqual(0, cx0)
                self.assertLessEqual(cx0, rx0)
                self.assertLessEqual(rx1, cx1)
                self.assertLessEqual(cx1, 1280)
                self.assertLessEqual(0, cy0)
                self.assertLessEqual(cy0, ry0)
                self.assertLessEqual(ry1, cy1)
                self.assertLessEqual(cy1, 720)
                loc = box["local_region"]
                self.assertGreaterEqual(loc["x"], 0.0)
                self.assertGreaterEqual(loc["y"], 0.0)
                self.assertLessEqual(loc["x"] + loc["w"], 1.00001)
                self.assertLessEqual(loc["y"] + loc["h"], 1.00001)

    def test_outpaint_layout_and_grid_size(self):
        layout = video_edit.outpaint_pixel_layout(
            {"left": 0.25, "right": 0.25, "top": 0.0, "bottom": 0.0}, 640, 352
        )
        self.assertEqual((layout["out_width"], layout["out_height"]), (960, 352))
        self.assertEqual((layout["pad_left"], layout["pad_right"], layout["pad_top"], layout["pad_bottom"]),
                         (160, 160, 0, 0))
        gw, gh = video_edit.fit_grid_size(960, 352, 640, 352)
        self.assertEqual(gw % 32, 0)
        self.assertEqual(gh % 32, 0)
        self.assertGreater(gw, gh)


class VideoEditGraphAndProjectTest(unittest.TestCase):
    def _make_project(self, fmt="16:9", src_size=(640, 352), frames=124, kind="footage"):
        source = {"id": "orig", "file": "source.mp4", "subfolder": "h3take_projects/demo/clips",
                  "frames": frames, "size": list(src_size)}
        shot = {"id": "c1", "name": "Hero shot", "kind": kind, "action": "Original shot.",
                "seconds": 5, "takes": [source], "active": "orig"}
        project = store.new_project("Demo")
        store.set_project(project, {"format": fmt})
        project["clips"] = [shot]
        project["timeline"] = [{"id": "i1", "clip": "c1", "start": 0, "in": 0, "out": frames}]
        return project, shot

    def test_region_mask_edit_wires_edit_mask_apply_mask_and_strict_plate_for_draft_and_final(self):
        project, shot = self._make_project()
        timeline_before = copy.deepcopy(project["timeline"])
        region = {"x": 0.2, "y": 0.25, "w": 0.35, "h": 0.4, "feather": 10}
        edit = {"take": "orig", "in": 24, "out": 96, "prompt": "Turn the mug gold.", "region": region}

        job, graph = store.plan_render(project, "demo", "c1", "draft", seed=42, available=HYPERFLOW, edit=edit)
        self.assertEqual(graph["213"]["class_type"], "H3LoadClip")
        self.assertEqual((graph["213"]["inputs"]["first"], graph["213"]["inputs"]["last"]), (24, 96))
        self.assertEqual(graph["240"]["class_type"], "H3EditMask")
        self.assertEqual(graph["240"]["inputs"]["mode"], "region")
        self.assertEqual(graph["260"]["class_type"], "H3SliceBatch")
        self.assertEqual(graph["245"]["class_type"], "H3ApplyEditMask")
        self.assertEqual(graph["15"]["inputs"]["latent_image"], ["245", 0])
        self.assertEqual(graph["250"]["class_type"], "H3CompositeSourcePlate")
        self.assertTrue(graph["250"]["inputs"]["strict_outside"])
        self.assertEqual(graph["250"]["inputs"]["feather_sigma"], 10.0)
        self.assertEqual(graph["18"]["inputs"]["images"], ["250", 0])
        self.assertEqual(graph["20"]["inputs"]["partial"], True)
        self.assertNotIn("251", graph)
        self.assertEqual(job["size"], [640, 352])

        # Finish draft render -> preserves active take, timeline, and clean take["edit"]["region"]
        job["id"] = "j_draft"
        store.add_pending(project, job)
        store.finish_render(project, "j_draft", {"filename": "c1_edit.mp4", "subfolder": "h3take_projects/demo/clips"},
                            {"poster": "c1_edit.jpg", "frames": 124})
        self.assertEqual(shot["active"], "orig")
        self.assertEqual(project["timeline"], timeline_before)
        draft_take = shot["takes"][-1]
        self.assertEqual(draft_take["edit"]["region"]["x"], 0.2)
        self.assertNotIn("source_size", draft_take["edit"])
        self.assertNotIn("file", draft_take["edit"])

        # Final render wires Pass-2 H3EditMask ("241"), Pass-2 H3ApplyEditMask ("246"), and strict plate ("250")
        _, final_graph = store.plan_render(project, "demo", "c1", "final", seed=42, available=HYPERFLOW | FINALS, edit=edit)
        self.assertEqual(final_graph["245"]["class_type"], "H3ApplyEditMask")
        self.assertEqual(final_graph["241"]["class_type"], "H3EditMask")
        self.assertEqual(final_graph["261"]["class_type"], "H3SliceBatch")
        self.assertEqual(final_graph["246"]["class_type"], "H3ApplyEditMask")
        self.assertEqual(final_graph["83"]["inputs"]["take"], ["246", 0])
        self.assertEqual(final_graph["250"]["class_type"], "H3CompositeSourcePlate")
        self.assertEqual(final_graph["250"]["inputs"]["source"], ["241", 0])
        self.assertEqual(final_graph["18"]["inputs"]["images"], ["250", 0])
        self.assertNotIn("20", final_graph)

        # Finishing the region-edited draft reuses latents, keeps Pass-2 H3ApplyEditMask, and forwards region to splice
        shot["active"] = draft_take["id"]
        fin_job, fin_graph = store.plan_render(project, "demo", "c1", "finish", available=HYPERFLOW | FINALS,
                                               has_latents=lambda _: True)
        self.assertEqual(fin_graph["15"]["class_type"], "H3LoadTake")
        self.assertNotIn("245", fin_graph)
        self.assertEqual(fin_graph["246"]["class_type"], "H3ApplyEditMask")
        self.assertEqual(fin_graph["250"]["class_type"], "H3CompositeSourcePlate")
        self.assertEqual(fin_job["splice"]["region"]["x"], 0.2)

    def test_cross_aspect_source_take_preserves_source_aspect_ratio_for_region_mask(self):
        # 16:9 source clip inside a 9:16 vertical project must NOT be center-cropped to 9:16 during region edit
        project, _ = self._make_project(fmt="9:16", src_size=(1280, 720))
        edit = {"take": "orig", "in": 0, "out": 72, "prompt": "Add neon sign",
                "region": {"x": 0.05, "y": 0.1, "w": 0.2, "h": 0.3}}
        _, graph = store.plan_render(project, "demo", "c1", "draft", available=HYPERFLOW, edit=edit)
        w, h = graph["10"]["inputs"]["width"], graph["10"]["inputs"]["height"]
        self.assertGreater(w, h)
        self.assertEqual((graph["240"]["inputs"]["target_width"], graph["240"]["inputs"]["target_height"]), (w, h))

    def test_crop_repaint_wires_paste_region_node_and_rejects_first_frame(self):
        project, shot = self._make_project(src_size=(1280, 720))
        edit = {"take": "orig", "in": 12, "out": 84, "prompt": "Crisp smiling expression",
                "region": {"x": 0.44, "y": 0.2, "w": 0.12, "h": 0.16, "feather": 6, "crop_repaint": True}}
        _, graph = store.plan_render(project, "demo", "c1", "draft", available=HYPERFLOW, edit=edit)
        self.assertEqual(graph["240"]["inputs"]["mode"], "crop_repaint")
        self.assertEqual(graph["245"]["class_type"], "H3ApplyEditMask")
        self.assertEqual(graph["250"]["class_type"], "H3CompositeSourcePlate")
        self.assertEqual(graph["251"]["class_type"], "H3PasteEditRegion")
        self.assertEqual(graph["251"]["inputs"]["source"], ["213", 0])
        self.assertEqual(graph["251"]["inputs"]["meta"], ["240", 2])
        self.assertEqual(graph["18"]["inputs"]["images"], ["251", 0])

        with self.assertRaises(ValueError):
            store.prompt_edit(shot, dict(edit, first={"file": "f.png"}))

    def test_outpaint_wires_shared_mask_pipeline_and_records_expanded_size(self):
        project, shot = self._make_project(fmt="9:16", src_size=(544, 960))
        edit = {"take": "orig", "in": 0, "out": 72, "prompt": "Extend the harbor skyline left and right",
                "outpaint": {"left": 0.5, "right": 0.5, "top": 0.0, "bottom": 0.0, "feather": 12}}
        job, graph = store.plan_render(project, "demo", "c1", "final", available=HYPERFLOW | FINALS, edit=edit)
        self.assertEqual(graph["240"]["class_type"], "H3EditMask")
        self.assertEqual(graph["240"]["inputs"]["mode"], "outpaint")
        self.assertEqual(graph["245"]["class_type"], "H3ApplyEditMask")
        self.assertEqual(graph["246"]["class_type"], "H3ApplyEditMask")
        self.assertEqual(graph["250"]["class_type"], "H3CompositeSourcePlate")
        self.assertTrue(graph["250"]["inputs"]["strict_outside"])
        # Expanded 544*(1+0.5+0.5) = 1088 x 960 -> landscape sampling canvas
        self.assertEqual(job["size"], [1088, 960])
        self.assertGreater(graph["10"]["inputs"]["width"], graph["10"]["inputs"]["height"])

        # Rejects invalid combinations
        with self.assertRaises(ValueError):
            store.prompt_edit(shot, dict(edit, region={"x": 0.1, "y": 0.1, "w": 0.3, "h": 0.3}))
        with self.assertRaises(ValueError):
            store.prompt_edit(shot, dict(edit, first={"file": "f.png"}))

    def test_project_save_merge_and_archive_preserve_region_and_outpaint_metadata(self):
        project, shot = self._make_project()
        base = copy.deepcopy(project)
        region_take = {
            "id": "t_reg", "file": "c1_t_reg.mp4", "subfolder": "h3take_projects/demo/clips",
            "poster": "c1_t_reg.jpg", "frames": 124, "quality": "draft", "seed": 99,
            "size": [640, 352],
            "edit": {"take": "orig", "in": 24, "out": 96, "prompt": "Red coat",
                     "region": {"x": 0.2, "y": 0.2, "w": 0.3, "h": 0.4, "feather": 8.0}},
        }
        shot["takes"].append(region_take)
        merged = store.merge_editor_save(base, copy.deepcopy(project), copy.deepcopy(project))
        self.assertEqual(merged["clips"][0]["takes"][-1]["edit"]["region"], region_take["edit"]["region"])

        with tempfile.TemporaryDirectory() as tmp:
            pdir = os.path.join(tmp, "proj")
            os.makedirs(os.path.join(pdir, "clips"))
            for name in ("source.mp4", "c1_t_reg.mp4", "c1_t_reg.jpg"):
                with open(os.path.join(pdir, "clips", name), "wb") as f:
                    f.write(b"fake")
            zip_path = os.path.join(tmp, "demo.zip")
            archive.pack(pdir, store.ROOT, "demo", project, "all", zip_path)
            _, unpacked = archive.read(zip_path)
            self.assertEqual(unpacked["clips"][0]["takes"][-1]["edit"]["region"], region_take["edit"]["region"])


@unittest.skipIf(torch is None, "needs torch")
class VideoEditCpuNodeExecutionTest(unittest.TestCase):
    def test_h3_apply_edit_mask_and_strict_plate_preserve_pixels_outside_region_bit_for_bit(self):
        # 5 frames, 64x96 (4x6 latent cells -> 2x3 32px DiT cells)
        H, W, N = 64, 96, 5
        src_np = np.zeros((N, H, W, 3), dtype=np.float32)
        src_np[..., 2] = 0.85  # pure blue source
        reg = {"x": 0.333333, "y": 0.0, "w": 0.333334, "h": 0.5, "feather": 6.0}

        canvas_np, mask_np, _ = video_edit.prepare_edit_canvas(src_np, mode="region", region=reg)
        self.assertEqual(canvas_np.shape, (N, H, W, 3))
        self.assertEqual(mask_np.shape, (1, H, W))

        # Run pooled_region_steps as H3ApplyEditMask does
        from latent_writer import pooled_region_steps
        pooled = pooled_region_steps(torch.from_numpy(mask_np), steps=2, height=H // 16, width=W // 16)
        self.assertEqual(tuple(pooled.shape), (1, 1, 2, 4, 6))
        self.assertLessEqual(set(pooled.unique().tolist()), {0.0, 1.0})
        # Left 32px column (lat cols 0..2) and bottom 32px row (lat rows 2..4) stay strictly locked (0.0)
        self.assertEqual(pooled[0, 0, :, :, 0:2].max().item(), 0.0)
        self.assertEqual(pooled[0, 0, :, 2:4, :].max().item(), 0.0)
        # Middle top 32px cell (lat rows 0..2, cols 2..4) is strictly active (1.0)
        self.assertEqual(pooled[0, 0, :, 0:2, 2:4].min().item(), 1.0)

        # Generated is solid red everywhere; strict_outside compositing MUST keep outside pixels bit-for-bit blue
        gen_np = np.zeros_like(src_np)
        gen_np[..., 0] = 0.95
        comp = motion_replace.composite_plate_harmonized(
            gen_np, canvas_np, mask_np, src_expand_px=0, gen_expand_px=0, feather_sigma=6.0, strict_outside=True,
        )
        outside = mask_np[0] < 0.5
        self.assertTrue(outside.any())
        self.assertEqual(float(np.max(np.abs(comp[:, outside, :] - src_np[:, outside, :]))), 0.0)
        # Deep interior of the region reaches generated red
        self.assertGreater(float(comp[0, 16, 48, 0]), 0.9)
        self.assertLess(float(comp[0, 16, 48, 2]), 0.1)

    def test_crop_repaint_paste_back_preserves_every_outside_pixel_bit_for_bit(self):
        H, W, N = 128, 160, 4
        src_np = np.full((N, H, W, 3), [0.1, 0.2, 0.8], dtype=np.float32)
        reg = {"x": 0.4, "y": 0.3, "w": 0.2, "h": 0.25, "feather": 4.0, "crop_repaint": True}
        crop_canvas, local_mask, meta = video_edit.prepare_edit_canvas(
            src_np, mode="crop_repaint", region=reg, target_width=128, target_height=128
        )
        self.assertEqual(crop_canvas.shape, (N, 128, 128, 3))
        self.assertEqual(local_mask.shape, (1, 128, 128))
        # Simulate repaint turning crop bright green inside local_mask
        gen_crop = np.full_like(crop_canvas, [0.1, 0.95, 0.1], dtype=np.float32)
        pasted = video_edit.paste_crop_region(gen_crop, src_np, reg, crop_box=meta["crop_box"], feather_px=4.0)
        full_mask = video_edit.build_region_mask(H, W, reg)
        outside = full_mask < 0.5
        self.assertEqual(float(np.max(np.abs(pasted[:, outside, :] - src_np[:, outside, :]))), 0.0)
        rx0, ry0, rx1, ry1 = video_edit.region_pixel_bounds(reg, W, H)
        cy, cx = (ry0 + ry1) // 2, (rx0 + rx1) // 2
        self.assertGreater(float(pasted[0, cy, cx, 1]), 0.9)

    def test_outpaint_canvas_and_strict_plate_preserve_interior_pixels_bit_for_bit(self):
        H, W, N = 64, 64, 3
        src_np = np.full((N, H, W, 3), [0.15, 0.25, 0.85], dtype=np.float32)
        op = {"left": 0.25, "right": 0.25, "top": 0.0, "bottom": 0.0, "feather": 4.0}
        canvas_np, mask_np, meta = video_edit.prepare_edit_canvas(src_np, mode="outpaint", outpaint=op)
        self.assertEqual(canvas_np.shape, (N, 64, 96, 3))
        self.assertEqual(mask_np.shape, (1, 64, 96))
        # Interior [16:80] has mask == 0; margins [0:16] & [80:96] have mask == 1
        self.assertEqual(float(mask_np[0, :, 16:80].max()), 0.0)
        self.assertEqual(float(mask_np[0, :, :16].min()), 1.0)
        self.assertEqual(float(mask_np[0, :, 80:].min()), 1.0)
        gen_np = np.full_like(canvas_np, [0.9, 0.8, 0.1], dtype=np.float32)
        comp = motion_replace.composite_plate_harmonized(
            gen_np, canvas_np, mask_np, src_expand_px=0, gen_expand_px=0, feather_sigma=4.0, strict_outside=True,
        )
        # Original interior stays 100% bit-for-bit untouched
        self.assertEqual(float(np.max(np.abs(comp[:, :, 16:80, :] - src_np))), 0.0)
        # Outer margin edge takes generated yellow
        self.assertGreater(float(comp[0, 32, 2, 0]), 0.85)
        self.assertGreater(float(comp[0, 32, 93, 0]), 0.85)

    def test_comfy_node_classes_execute_and_register_editor_twins(self):
        # Load nodes.py with lightweight CPU stubs for ComfyUI's comfy_api / folder_paths / nested_tensor.
        class _StubNested:
            def __init__(self, tensors):
                self.tensors = tuple(tensors)
                self.is_nested = True
            def unbind(self):
                return self.tensors

        class _StubInput:
            def __init__(self, name, **kwargs):
                self.name = name
                self.kwargs = kwargs

        class _StubOutput:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        class _StubSchema:
            def __init__(self, **kwargs):
                for k, v in kwargs.items():
                    setattr(self, k, v)

        class _StubComfyNode:
            pass

        class _StubNodeOutput(tuple):
            def __new__(cls, *vals):
                return super().__new__(cls, vals)

        class _StubIO:
            ComfyNode = _StubComfyNode
            Schema = _StubSchema
            NodeOutput = _StubNodeOutput
            Int = types.SimpleNamespace(Input=_StubInput)
            Float = types.SimpleNamespace(Input=_StubInput)
            String = types.SimpleNamespace(Input=_StubInput, Output=_StubOutput)
            Boolean = types.SimpleNamespace(Input=_StubInput)
            Combo = types.SimpleNamespace(Input=_StubInput)
            Image = types.SimpleNamespace(Input=_StubInput, Output=_StubOutput)
            Mask = types.SimpleNamespace(Input=_StubInput, Output=_StubOutput)
            Latent = types.SimpleNamespace(Input=_StubInput, Output=_StubOutput)
            Vae = types.SimpleNamespace(Input=_StubInput)
            Audio = types.SimpleNamespace(Input=_StubInput, Output=_StubOutput)
            Model = types.SimpleNamespace(Input=_StubInput, Output=_StubOutput)
            Clip = types.SimpleNamespace(Input=_StubInput, Output=_StubOutput)
            Conditioning = types.SimpleNamespace(Input=_StubInput, Output=_StubOutput)
            Autogrow = types.SimpleNamespace(Input=_StubInput, TemplatePrefix=lambda **k: k)

        comfy_mod = types.ModuleType("comfy")
        comfy_mod.__path__ = []
        nested_mod = types.ModuleType("comfy.nested_tensor")
        nested_mod.NestedTensor = _StubNested
        comfy_mod.nested_tensor = nested_mod
        comfy_api = types.ModuleType("comfy_api")
        comfy_api.__path__ = []
        comfy_latest = types.ModuleType("comfy_api.latest")
        comfy_latest.io = _StubIO
        comfy_latest.ui = types.SimpleNamespace()
        comfy_latest.InputImpl = types.SimpleNamespace()
        folder_paths = types.ModuleType("folder_paths")
        folder_paths.models_dir = tempfile.gettempdir()
        folder_paths.folder_names_and_paths = {}
        folder_paths.add_model_folder_path = lambda *a, **k: None
        folder_paths.get_output_directory = lambda: tempfile.gettempdir()
        folder_paths.get_input_directory = lambda: tempfile.gettempdir()
        folder_paths.get_filename_list = lambda *a, **k: []

        pkg_name = "_h3_nodes_cpu_testpkg"
        pkg_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [pkg_dir]
        clipproj_stub = types.ModuleType(pkg_name + ".clipproj")
        clipproj_stub.register_folder = lambda: None
        hyperflow_stub = types.ModuleType(pkg_name + ".hyperflow")
        hyperflow_stub.gguf_missing = lambda: None
        hyperflow_stub.DEFAULT_STEPS = 6
        stubs = {
            "comfy": comfy_mod,
            "comfy.nested_tensor": nested_mod,
            "comfy_api": comfy_api,
            "comfy_api.latest": comfy_latest,
            "folder_paths": folder_paths,
            pkg_name: pkg,
            pkg_name + ".h3lora": types.ModuleType(pkg_name + ".h3lora"),
            pkg_name + ".hyperflow": hyperflow_stub,
            pkg_name + ".clipproj": clipproj_stub,
        }
        with mock.patch.dict(sys.modules, stubs):
            nodes_mod = importlib.import_module(pkg_name + ".nodes")
            from policy import editor_id

            for node_id in ("H3EditMask", "H3PasteEditRegion", "H3ApplyEditMask", "H3CompositeSourcePlate"):
                self.assertIn(node_id, nodes_mod.NODE_CLASS_MAPPINGS)
                self.assertIn(editor_id(node_id), nodes_mod.NODE_CLASS_MAPPINGS)

            # Execute H3EditMask -> H3ApplyEditMask -> H3CompositeSourcePlate -> H3PasteEditRegion on CPU
            src = torch.zeros(5, 64, 96, 3, dtype=torch.float32)
            src[..., 2] = 0.8
            canvas, mask, meta = nodes_mod.H3EditMask.execute(
                src, mode="region", x=0.333333, y=0.0, w=0.333334, h=0.5, target_width=96, target_height=64,
            )
            class _StubVAE:
                def encode(self, frames):
                    return torch.full((1, 24, 2, frames.shape[1] // 16, frames.shape[2] // 16), 3.0)
            latent = {"samples": _StubNested((torch.zeros(1, 24, 2, 4, 6), torch.zeros(1, 32, 2, 10)))}
            masked_lat = nodes_mod.H3ApplyEditMask.execute(latent, _StubVAE(), canvas, mask, overlap_frames=0)[0]
            lat_v, _ = masked_lat["samples"].unbind()
            mask_v, _ = masked_lat["noise_mask"].unbind()
            self.assertEqual(lat_v.min().item(), 3.0)
            self.assertEqual(mask_v[0, 0, :, :, 0:2].max().item(), 0.0)
            self.assertEqual(mask_v[0, 0, :, 0:2, 2:4].min().item(), 1.0)

            gen = torch.zeros_like(src)
            gen[..., 0] = 0.9
            comp = nodes_mod.H3CompositeSourcePlate.execute(
                gen, canvas, mask, src_expand_px=0, gen_expand_px=0, feather_sigma=4.0, strict_outside=True,
            )[0]
            outside = mask[0] < 0.5
            self.assertEqual((comp[:, outside, :] - src[:, outside, :]).abs().max().item(), 0.0)

            crop_canvas, crop_mask, crop_meta = nodes_mod.H3EditMask.execute(
                src, mode="crop_repaint", x=0.4, y=0.25, w=0.2, h=0.25, target_width=64, target_height=64,
            )
            gen_crop = torch.ones_like(crop_canvas) * 0.9
            pasted = nodes_mod.H3PasteEditRegion.execute(
                gen_crop, src, x=0.4, y=0.25, w=0.2, h=0.25, meta=crop_meta, feather_px=2.0,
            )[0]
            self.assertEqual(tuple(pasted.shape), (5, 64, 96, 3))
            self.assertEqual((pasted[:, 0:8, 0:8, :] - src[:, 0:8, 0:8, :]).abs().max().item(), 0.0)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe")
class VideoEditSyntheticMediaTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="h3_video_edit_media_")
        self.clips_dir = os.path.join(self.tmp, store.ROOT, "p", "clips")
        os.makedirs(self.clips_dir, exist_ok=True)
        self.api, self.stubs = _load_editor_api_in_temp(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _probe(path):
        out = subprocess.check_output([
            "ffprobe", "-v", "error", "-count_frames",
            "-show_entries", "stream=codec_type,codec_name,width,height,nb_read_frames,sample_rate,channels",
            "-of", "json", path,
        ], text=True)
        streams = json.loads(out)["streams"]
        v = next(s for s in streams if s["codec_type"] == "video")
        a = next((s for s in streams if s["codec_type"] == "audio"), None)
        return {
            "width": int(v["width"]), "height": int(v["height"]), "frames": int(v["nb_read_frames"]),
            "audio": None if a is None else {
                "codec": a["codec_name"], "sample_rate": int(a["sample_rate"]),
                "channels": int(a["channels"]), "packets": int(a["nb_read_frames"]),
            },
        }

    @staticmethod
    def _read_frame_rgb(path, frame_idx, width, height):
        raw = subprocess.check_output([
            "ffmpeg", "-v", "error", "-i", path,
            "-vf", f"select=eq(n\\,{frame_idx})", "-frames:v", "1",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ])
        return np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3)

    async def _probe_async(self, path, count=True):
        info = self._probe(path)
        return {"width": info["width"], "height": info["height"], "frames": info["frames"]}

    async def test_assemble_prompt_edit_region_preserves_outside_pixels_other_frames_and_audio(self):
        src = os.path.join(self.clips_dir, "src.mp4")
        ren = os.path.join(self.clips_dir, "ren.mp4")
        # 320x240, 4s = 96 frames @ 24fps, solid blue + 440Hz AAC audio
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=#1840d0:s=320x240:r=24:d=4",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4",
            "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", "-c:a", "aac", src,
        ], check=True)
        # 2s = 48 frames rendered at lower draft size 160x120, solid bright red
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=#e02020:s=160x120:r=24:d=2",
            "-frames:v", "48", "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", ren,
        ], check=True)

        src_probe = self._probe(src)
        region = {"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5, "feather": 8.0}
        with mock.patch.dict(sys.modules, self.stubs), \
             mock.patch.object(self.api, "video_info", side_effect=self._probe_async):
            out = await self.api.assemble_prompt_edit(ren, {
                "file": "src.mp4", "subfolder": store.ROOT + "/p/clips",
                "in": 24, "out": 72, "frames": 96, "region": region,
            })

        out_probe = self._probe(out)
        self.assertEqual((out_probe["width"], out_probe["height"], out_probe["frames"]), (320, 240, 96))
        # Original audio stream copied verbatim (same codec, sample rate, channels, packet count)
        self.assertEqual(out_probe["audio"], src_probe["audio"])

        # Prefix frame (frame 10) and suffix frame (frame 85) remain blue everywhere
        for idx in (10, 85):
            f_src = self._read_frame_rgb(src, idx, 320, 240).astype(np.float32)
            f_out = self._read_frame_rgb(out, idx, 320, 240).astype(np.float32)
            self.assertLess(float(np.abs(f_out - f_src).mean()), 3.0)

        # Edited frame (frame 48): outside mask [80:240, 60:180] stays blue; center turns red
        mid_src = self._read_frame_rgb(src, 48, 320, 240).astype(np.float32)
        mid_out = self._read_frame_rgb(out, 48, 320, 240).astype(np.float32)
        # Top-left outside corner [0:50, 0:70] matches source closely
        self.assertLess(float(np.abs(mid_out[:50, :70] - mid_src[:50, :70]).mean()), 3.0)
        # Bottom-right outside corner [190:240, 250:320] matches source closely
        self.assertLess(float(np.abs(mid_out[190:, 250:] - mid_src[190:, 250:]).mean()), 3.0)
        # Interior center [100:140, 120:200] is clearly red (R > 180, B < 60)
        center = mid_out[100:140, 120:200]
        self.assertGreater(float(center[..., 0].mean()), 180.0)
        self.assertLess(float(center[..., 2].mean()), 60.0)

    async def test_assemble_prompt_edit_outpaint_expands_canvas_and_preserves_interior_and_audio(self):
        src = os.path.join(self.clips_dir, "op_src.mp4")
        ren = os.path.join(self.clips_dir, "op_ren.mp4")
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=#1840d0:s=320x240:r=24:d=3",
            "-f", "lavfi", "-i", "sine=frequency=520:sample_rate=48000:duration=3",
            "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", "-c:a", "aac", src,
        ], check=True)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=#20c030:s=480x240:r=24:d=3",
            "-frames:v", "72", "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", ren,
        ], check=True)

        src_probe = self._probe(src)
        outpaint = {"left": 0.25, "right": 0.25, "top": 0.0, "bottom": 0.0, "feather": 6.0}
        with mock.patch.dict(sys.modules, self.stubs), \
             mock.patch.object(self.api, "video_info", side_effect=self._probe_async):
            out = await self.api.assemble_prompt_edit(ren, {
                "file": "op_src.mp4", "subfolder": store.ROOT + "/p/clips",
                "in": 0, "out": 72, "frames": 72, "outpaint": outpaint,
            })

        out_probe = self._probe(out)
        self.assertEqual((out_probe["width"], out_probe["height"], out_probe["frames"]), (480, 240, 72))
        self.assertEqual(out_probe["audio"], src_probe["audio"])

        frame = self._read_frame_rgb(out, 36, 480, 240).astype(np.float32)
        src_frame = self._read_frame_rgb(src, 36, 320, 240).astype(np.float32)
        # Original interior [80:400] matches original blue source
        self.assertLess(float(np.abs(frame[:, 80:400] - src_frame).mean()), 3.0)
        # Left margin [0:60] and right margin [420:480] carry generated green
        self.assertGreater(float(frame[:, :60, 1].mean()), 160.0)
        self.assertGreater(float(frame[:, 420:, 1].mean()), 160.0)

    async def test_assemble_splice_region_preserves_outside_pixels_and_audio(self):
        base = os.path.join(self.clips_dir, "base.mp4")
        part = os.path.join(self.clips_dir, "part.mp4")
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=#1840d0:s=320x240:r=24:d=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", "-c:a", "aac", base,
        ], check=True)
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=#e0d010:s=320x240:r=24:d=2",
            "-frames:v", "48", "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", part,
        ], check=True)
        base_probe = self._probe(base)
        with mock.patch.dict(sys.modules, self.stubs), \
             mock.patch.object(self.api, "video_info", side_effect=self._probe_async):
            out = await self.api.assemble_splice(part, {
                "file": "base.mp4", "subfolder": store.ROOT + "/p/clips",
                "frames": 72, "in": 12, "out": 60, "trim_start": 0, "is_edit": True,
                "region": {"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5, "feather": 6.0},
            })
        out_probe = self._probe(out)
        self.assertEqual((out_probe["width"], out_probe["height"], out_probe["frames"]), (320, 240, 72))
        self.assertEqual(out_probe["audio"], base_probe["audio"])
        mid = self._read_frame_rgb(out, 36, 320, 240).astype(np.float32)
        src_mid = self._read_frame_rgb(base, 36, 320, 240).astype(np.float32)
        self.assertLess(float(np.abs(mid[:50, :70] - src_mid[:50, :70]).mean()), 3.0)
        self.assertGreater(float(mid[100:140, 120:200, 0].mean()), 180.0)


if __name__ == "__main__":
    unittest.main()
