"""Targeted video edit geometry, masking, outpaint canvas preparation, and strict-outside compositing.

Pure Python + NumPy + Pillow (+ SciPy EDT when feathering). No ComfyUI import, so project.py,
editor_api.py, nodes.py, and CPU tests share the exact same pixel and mask rules.
"""

import math
import numpy as np

REGION_MIN_FRAC = 0.01
DEFAULT_FEATHER_PX = 8.0
MAX_FEATHER_PX = 64.0
MAX_OUTPAINT_PAD = 1.0
MAX_OUTPAINT_AXIS_SUM = 1.5
GRID_STEP = 32
MIN_GRID_SIDE = 128
MAX_GRID_SIDE = 2048


def _is_number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _even(value, minimum=2):
    n = int(round(value))
    if n <= 0:
        return 0
    return max(minimum, n - (n % 2))


def clean_feather(value, default=DEFAULT_FEATHER_PX):
    if value is None:
        return float(default)
    if not _is_number(value) or not 0.0 <= float(value) <= MAX_FEATHER_PX:
        raise ValueError("feather must be a number from 0 to %g pixels" % MAX_FEATHER_PX)
    return round(float(value), 2)


def clean_region(value):
    """Validate and normalize a source-frame rectangle mask: {x, y, w, h[, feather, crop_repaint]}."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("region must be an object with x, y, w and h in fractions of the source frame")
    allowed = {"x", "y", "w", "h", "feather", "crop_repaint"}
    unknown = set(value) - allowed
    if unknown:
        raise ValueError("region has unexpected fields: %s" % ", ".join(sorted(unknown)))
    for key in ("x", "y", "w", "h"):
        if key not in value or not _is_number(value[key]):
            raise ValueError("region needs numeric x, y, w and h from 0 to 1")
    x, y, w, h = (float(value[k]) for k in ("x", "y", "w", "h"))
    if not (0.0 <= x < 1.0 and 0.0 <= y < 1.0):
        raise ValueError("region x and y must be between 0 and 1")
    if not (REGION_MIN_FRAC <= w <= 1.0 and REGION_MIN_FRAC <= h <= 1.0):
        raise ValueError("region width and height must be between %g and 1" % REGION_MIN_FRAC)
    if x + w > 1.000001 or y + h > 1.000001:
        raise ValueError("region must stay inside the source frame (x + w <= 1, y + h <= 1)")
    x = round(x, 6)
    y = round(y, 6)
    w = round(min(w, 1.0 - x), 6)
    h = round(min(h, 1.0 - y), 6)
    if w < REGION_MIN_FRAC or h < REGION_MIN_FRAC:
        raise ValueError("region width and height must be at least %g" % REGION_MIN_FRAC)
    feather = clean_feather(value.get("feather"))
    crop_repaint = value.get("crop_repaint", False)
    if not isinstance(crop_repaint, bool):
        raise ValueError("region crop_repaint must be true or false")
    out = {"x": x, "y": y, "w": w, "h": h, "feather": feather}
    if crop_repaint:
        out["crop_repaint"] = True
    return out


def clean_outpaint(value):
    """Validate and normalize source canvas outpaint margins: {left, right, top, bottom[, feather]}."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("outpaint must be an object with left, right, top and bottom fractions")
    allowed = {"left", "right", "top", "bottom", "feather"}
    unknown = set(value) - allowed
    if unknown:
        raise ValueError("outpaint has unexpected fields: %s" % ", ".join(sorted(unknown)))
    sides = {}
    for key in ("left", "right", "top", "bottom"):
        raw = value.get(key, 0.0)
        if not _is_number(raw) or not 0.0 <= float(raw) <= MAX_OUTPAINT_PAD:
            raise ValueError("outpaint %s must be a number from 0 to %g" % (key, MAX_OUTPAINT_PAD))
        sides[key] = round(float(raw), 6)
    if max(sides.values()) < REGION_MIN_FRAC:
        raise ValueError("outpaint needs at least one margin of at least %g" % REGION_MIN_FRAC)
    if sides["left"] + sides["right"] > MAX_OUTPAINT_AXIS_SUM + 1e-6:
        raise ValueError("outpaint left + right cannot exceed %g" % MAX_OUTPAINT_AXIS_SUM)
    if sides["top"] + sides["bottom"] > MAX_OUTPAINT_AXIS_SUM + 1e-6:
        raise ValueError("outpaint top + bottom cannot exceed %g" % MAX_OUTPAINT_AXIS_SUM)
    sides["feather"] = clean_feather(value.get("feather"))
    return sides


def region_pixel_bounds(region, width, height):
    """Exact integer pixel bounds (x0, y0, x1, y1) inside [0..width] x [0..height]."""
    width, height = int(width), int(height)
    x0 = max(0, min(width - 1, int(round(float(region["x"]) * width))))
    y0 = max(0, min(height - 1, int(round(float(region["y"]) * height))))
    x1 = max(x0 + 1, min(width, int(round((float(region["x"]) + float(region["w"])) * width))))
    y1 = max(y0 + 1, min(height, int(round((float(region["y"]) + float(region["h"])) * height))))
    return x0, y0, x1, y1


def crop_repaint_box(region, width, height, context_scale=2.2, min_frac=0.25):
    """Compute a padded context window around a small/distant region for high-token repaint.

    Returns {crop_box: [cx0, cy0, cx1, cy1], local_region: {x, y, w, h}, width: cw, height: ch}.
    """
    width, height = int(width), int(height)
    rx0, ry0, rx1, ry1 = region_pixel_bounds(region, width, height)
    rw, rh = rx1 - rx0, ry1 - ry0

    cw = min(width, max(int(round(rw * context_scale)), int(round(width * min_frac)), rw + 32))
    ch = min(height, max(int(round(rh * context_scale)), int(round(height * min_frac)), rh + 32))

    # Avoid extreme ribbon crops that distort H3 sampling; expand the shorter side when room allows.
    if cw > ch * 2:
        ch = min(height, max(ch, int(round(cw / 2.0))))
    elif ch > cw * 2:
        cw = min(width, max(cw, int(round(ch / 2.0))))

    cw = max(rw, min(width, cw - (cw % 2) if cw >= 2 and width >= 2 else cw))
    ch = max(rh, min(height, ch - (ch % 2) if ch >= 2 and height >= 2 else ch))
    if cw < rw:
        cw = rw
    if ch < rh:
        ch = rh

    rcx = (rx0 + rx1) / 2.0
    rcy = (ry0 + ry1) / 2.0
    cx0 = int(round(rcx - cw / 2.0))
    cy0 = int(round(rcy - ch / 2.0))
    cx0 = max(0, min(width - cw, cx0))
    cy0 = max(0, min(height - ch, cy0))
    # Guarantee the region stays completely inside the crop window.
    if cx0 > rx0:
        cx0 = rx0
    if cx0 + cw < rx1:
        cx0 = max(0, rx1 - cw)
    if cy0 > ry0:
        cy0 = ry0
    if cy0 + ch < ry1:
        cy0 = max(0, ry1 - ch)
    cx1 = min(width, cx0 + cw)
    cy1 = min(height, cy0 + ch)
    cw, ch = cx1 - cx0, cy1 - cy0

    local = {
        "x": round((rx0 - cx0) / float(cw), 6),
        "y": round((ry0 - cy0) / float(ch), 6),
        "w": round((rx1 - rx0) / float(cw), 6),
        "h": round((ry1 - ry0) / float(ch), 6),
    }
    return {
        "crop_box": [cx0, cy0, cx1, cy1],
        "local_region": local,
        "width": cw,
        "height": ch,
    }


def outpaint_pixel_layout(outpaint, src_width, src_height):
    """Compute even-pixel expanded canvas dimensions and source placement offset."""
    src_width, src_height = int(src_width), int(src_height)
    pad_l = _even(src_width * float(outpaint["left"])) if outpaint["left"] > 0 else 0
    pad_r = _even(src_width * float(outpaint["right"])) if outpaint["right"] > 0 else 0
    pad_t = _even(src_height * float(outpaint["top"])) if outpaint["top"] > 0 else 0
    pad_b = _even(src_height * float(outpaint["bottom"])) if outpaint["bottom"] > 0 else 0
    if outpaint["left"] > 0 and pad_l == 0:
        pad_l = 2
    if outpaint["right"] > 0 and pad_r == 0:
        pad_r = 2
    if outpaint["top"] > 0 and pad_t == 0:
        pad_t = 2
    if outpaint["bottom"] > 0 and pad_b == 0:
        pad_b = 2
    out_w = _even(src_width + pad_l + pad_r)
    out_h = _even(src_height + pad_t + pad_b)
    return {
        "src_width": src_width,
        "src_height": src_height,
        "out_width": out_w,
        "out_height": out_h,
        "pad_left": pad_l,
        "pad_right": out_w - src_width - pad_l,
        "pad_top": pad_t,
        "pad_bottom": out_h - src_height - pad_t,
    }


def fit_grid_size(aspect_w, aspect_h, base_w, base_h, step=GRID_STEP):
    """Snap a target aspect ratio onto H3's 32px grid within the same pixel budget as (base_w, base_h)."""
    aspect_w = max(1.0, float(aspect_w))
    aspect_h = max(1.0, float(aspect_h))
    base_w = max(step, int(base_w))
    base_h = max(step, int(base_h))
    # Preserve exact project grid size when aspect ratios already match closely.
    if abs((aspect_w / aspect_h) - (base_w / float(base_h))) < 0.03:
        return base_w, base_h
    budget = float(base_w * base_h)
    ratio = aspect_w / aspect_h
    raw_w = math.sqrt(budget * ratio)
    raw_h = raw_w / ratio

    def snap(v):
        return max(MIN_GRID_SIDE, min(MAX_GRID_SIDE, int(round(v / float(step))) * step))

    return snap(raw_w), snap(raw_h)


def build_region_mask(height, width, region):
    """Strict binary float32 [height, width] mask: 1.0 inside region, 0.0 outside."""
    height, width = int(height), int(width)
    x0, y0, x1, y1 = region_pixel_bounds(region, width, height)
    mask = np.zeros((height, width), dtype=np.float32)
    mask[y0:y1, x0:x1] = 1.0
    return mask


def build_outpaint_mask(height, width, pad_left, pad_top, inner_width, inner_height):
    """Strict binary float32 [height, width] mask: 0.0 inside original source box, 1.0 in margins."""
    height, width = int(height), int(width)
    mask = np.ones((height, width), dtype=np.float32)
    x0 = max(0, min(width, int(pad_left)))
    y0 = max(0, min(height, int(pad_top)))
    x1 = max(x0, min(width, x0 + int(inner_width)))
    y1 = max(y0, min(height, y0 + int(inner_height)))
    mask[y0:y1, x0:x1] = 0.0
    return mask


def inward_feathered_alpha(binary_mask, feather_px=DEFAULT_FEATHER_PX):
    """Strictly preserve outside-mask pixels (alpha == 0.0) while feathering smoothly inward.

    Every pixel where binary_mask <= 0.5 gets exact alpha = 0.0, so compositing never bleeds
    generated pixels outside the edit boundary. Inside the mask, alpha ramps smoothly from the
    boundary inward across feather_px pixels using Euclidean distance to the outside (~mask).
    """
    inside = np.asarray(binary_mask, dtype=np.float32) > 0.5
    if not inside.any():
        return np.zeros(inside.shape, dtype=np.float32)
    if inside.all() or float(feather_px) <= 0.0:
        return inside.astype(np.float32)

    from scipy.ndimage import distance_transform_edt

    dist_in = distance_transform_edt(inside).astype(np.float32)
    max_dist = float(dist_in[inside].max())
    # Keep tiny regions reaching full opacity in their center instead of fading out completely.
    eff_feather = min(float(feather_px), max(1.0, max_dist))
    t = np.clip((dist_in - 0.5) / eff_feather, 0.0, 1.0)
    alpha = t * t * (3.0 - 2.0 * t)
    # Guarantee exact 0.0 everywhere outside the binary mask.
    alpha = np.where(inside, alpha, 0.0).astype(np.float32)
    return alpha


def _resize_frames_rgb(frames_np, width, height):
    """Resize [N, H, W, 3] float32 [0, 1] frames to (height, width) with bicubic filtering."""
    from PIL import Image

    arr = np.asarray(frames_np, dtype=np.float32)[..., :3]
    N, H, W, _ = arr.shape
    if H == height and W == width:
        return arr
    out = np.empty((N, height, width, 3), dtype=np.float32)
    for i in range(N):
        im = Image.fromarray(np.clip(np.round(arr[i] * 255.0), 0, 255).astype(np.uint8))
        out[i] = np.asarray(im.resize((width, height), Image.BICUBIC), dtype=np.float32) / 255.0
    return out


def prepare_edit_canvas(source_np, mode="region", region=None, outpaint=None, target_width=0, target_height=0):
    """Build the (canvas_frames, binary_mask, meta) tuple for H3EditMask.

    - region: keeps full source framing (resized to target_width x target_height if requested)
      with binary mask 1.0 inside region, 0.0 outside.
    - crop_repaint: crops a padded context window around region for higher token density and
      builds the aligned local binary mask inside that crop.
    - outpaint: places source frames inside an edge-replicated expanded canvas with binary mask
      0.0 strictly inside the original frame and 1.0 in the outpainted margins.
    """
    src = np.asarray(source_np, dtype=np.float32)[..., :3]
    N, H, W, _ = src.shape
    tw, th = int(target_width or 0), int(target_height or 0)

    if mode == "region":
        reg = clean_region(region)
        if reg is None:
            raise ValueError("region mode requires region coordinates")
        out_w, out_h = (tw, th) if (tw > 0 and th > 0) else (W, H)
        canvas = _resize_frames_rgb(src, out_w, out_h)
        mask = build_region_mask(out_h, out_w, reg)[None]
        meta = {"mode": "region", "source_size": [W, H], "canvas_size": [out_w, out_h], "region": reg}
        return canvas, mask, meta

    if mode == "crop_repaint":
        reg = clean_region(region)
        if reg is None:
            raise ValueError("crop_repaint mode requires region coordinates")
        box = crop_repaint_box(reg, W, H)
        cx0, cy0, cx1, cy1 = box["crop_box"]
        cropped = src[:, cy0:cy1, cx0:cx1, :].copy()
        out_w, out_h = (tw, th) if (tw > 0 and th > 0) else (cx1 - cx0, cy1 - cy0)
        canvas = _resize_frames_rgb(cropped, out_w, out_h)
        mask = build_region_mask(out_h, out_w, box["local_region"])[None]
        meta = {
            "mode": "crop_repaint",
            "source_size": [W, H],
            "canvas_size": [out_w, out_h],
            "crop_box": box["crop_box"],
            "local_region": box["local_region"],
            "region": reg,
        }
        return canvas, mask, meta

    if mode == "outpaint":
        op = clean_outpaint(outpaint)
        if op is None:
            raise ValueError("outpaint mode requires outpaint margins")
        layout = outpaint_pixel_layout(op, W, H)
        out_w, out_h = layout["out_width"], layout["out_height"]
        pad_l, pad_r = layout["pad_left"], layout["pad_right"]
        pad_t, pad_b = layout["pad_top"], layout["pad_bottom"]

        if tw > 0 and th > 0 and (tw != out_w or th != out_h):
            # Scale interior proportionally onto target canvas so mask interior aligns pixel-perfectly.
            sx = tw / float(out_w)
            sy = th / float(out_h)
            t_pad_l = max(0, min(tw - 2, int(round(pad_l * sx))))
            t_pad_t = max(0, min(th - 2, int(round(pad_t * sy))))
            t_inner_w = max(2, min(tw - t_pad_l, int(round(W * sx))))
            t_inner_h = max(2, min(th - t_pad_t, int(round(H * sy))))
            t_pad_r = max(0, tw - t_pad_l - t_inner_w)
            t_pad_b = max(0, th - t_pad_t - t_inner_h)
            inner = _resize_frames_rgb(src, t_inner_w, t_inner_h)
            canvas = np.pad(inner, ((0, 0), (t_pad_t, t_pad_b), (t_pad_l, t_pad_r), (0, 0)), mode="edge")
            mask = build_outpaint_mask(th, tw, t_pad_l, t_pad_t, t_inner_w, t_inner_h)[None]
            meta = dict(layout, mode="outpaint", canvas_size=[tw, th],
                        canvas_inner=[t_pad_l, t_pad_t, t_inner_w, t_inner_h])
        else:
            canvas = np.pad(src, ((0, 0), (pad_t, pad_b), (pad_l, pad_r), (0, 0)), mode="edge")
            mask = build_outpaint_mask(out_h, out_w, pad_l, pad_t, W, H)[None]
            meta = dict(layout, mode="outpaint", canvas_size=[out_w, out_h],
                        canvas_inner=[pad_l, pad_t, W, H])
        return canvas.astype(np.float32), mask, meta

    raise ValueError("unknown edit mask mode: %s" % mode)


def paste_crop_region(generated_crop_np, full_source_np, region, crop_box=None, feather_px=DEFAULT_FEATHER_PX):
    """Paste a generated crop repaint back into the full source frame with strict outside preservation."""
    gen = np.asarray(generated_crop_np, dtype=np.float32)[..., :3]
    src = np.asarray(full_source_np, dtype=np.float32)[..., :3]
    N = gen.shape[0]
    if src.shape[0] > N:
        src = src[:N]
    elif src.shape[0] < N:
        src = np.concatenate([src, np.repeat(src[-1:], N - src.shape[0], axis=0)], axis=0)
    _, H, W, _ = src.shape
    reg = clean_region(region)
    if crop_box is None:
        cx0, cy0, cx1, cy1 = crop_repaint_box(reg, W, H)["crop_box"]
    else:
        cx0, cy0, cx1, cy1 = (int(v) for v in crop_box)
        cx0 = max(0, min(W - 1, cx0))
        cy0 = max(0, min(H - 1, cy0))
        cx1 = max(cx0 + 1, min(W, cx1))
        cy1 = max(cy0 + 1, min(H, cy1))

    resized_crop = _resize_frames_rgb(gen, cx1 - cx0, cy1 - cy0)
    full_gen = src.copy()
    full_gen[:, cy0:cy1, cx0:cx1, :] = resized_crop

    mask = build_region_mask(H, W, reg)
    alpha = inward_feathered_alpha(mask, feather_px)[None, ..., None]
    out = np.where(alpha > 0.0, np.clip(full_gen * alpha + src * (1.0 - alpha), 0.0, 1.0), src)
    return out.astype(np.float32)


def write_alpha_mask_png(path, width, height, region=None, outpaint=None, src_width=None, src_height=None):
    """Write an 8-bit grayscale alpha mask PNG for FFmpeg alphamerge+overlay compositing.

    Pixel value 0 means keep original source pixel untouched; 255 means full generated pixel.
    Outside the mask region (or inside the original source box for outpaint), values are strictly 0.
    """
    from PIL import Image

    width, height = int(width), int(height)
    if region is not None:
        reg = clean_region(region)
        binary = build_region_mask(height, width, reg)
        alpha = inward_feathered_alpha(binary, reg.get("feather", DEFAULT_FEATHER_PX))
    elif outpaint is not None:
        op = clean_outpaint(outpaint)
        sw = int(src_width or width)
        sh = int(src_height or height)
        layout = outpaint_pixel_layout(op, sw, sh)
        binary = build_outpaint_mask(height, width, layout["pad_left"], layout["pad_top"], sw, sh)
        alpha = inward_feathered_alpha(binary, op.get("feather", DEFAULT_FEATHER_PX))
    else:
        raise ValueError("write_alpha_mask_png requires region or outpaint")

    arr = np.clip(np.round(alpha * 255.0), 0, 255).astype(np.uint8)
    # Double-ensure strict 0 outside the binary mask even after uint8 quantization.
    arr = np.where(binary > 0.5, arr, 0).astype(np.uint8)
    Image.fromarray(arr, mode="L").save(path)
    return path
