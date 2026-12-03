// Pure geometry, coordinate mapping, and validation helpers for targeted Video Edit
// (region mask repaint, close-up crop repaint, and canvas outpaint).
import { cropWindow } from "./crop.js";

export const EDIT_MIN_SECONDS = 2;
export const EDIT_MAX_SECONDS = 15;
export const REGION_MIN_FRAC = 0.01;
export const DEFAULT_FEATHER_PX = 8;
export const MAX_FEATHER_PX = 64;
export const MAX_OUTPAINT_PAD = 1.0;
export const MAX_OUTPAINT_AXIS_SUM = 1.5;
export const DEFAULT_REGION = { x: 0.25, y: 0.2, w: 0.5, h: 0.5 };

const round6 = (v) => Math.round(v * 1e6) / 1e6;

function even(value, minimum = 2) {
  const n = Math.round(value);
  if (n <= 0) return 0;
  return Math.max(minimum, n - (n % 2));
}

export function clampRegion(region, minFrac = REGION_MIN_FRAC) {
  const src = region || DEFAULT_REGION;
  const minW = Math.max(0.001, Math.min(1, Number(minFrac) || REGION_MIN_FRAC));
  let w = Number(src.w);
  let h = Number(src.h);
  if (!Number.isFinite(w)) w = DEFAULT_REGION.w;
  if (!Number.isFinite(h)) h = DEFAULT_REGION.h;
  w = Math.max(minW, Math.min(1, w));
  h = Math.max(minW, Math.min(1, h));
  let x = Number(src.x);
  let y = Number(src.y);
  if (!Number.isFinite(x)) x = DEFAULT_REGION.x;
  if (!Number.isFinite(y)) y = DEFAULT_REGION.y;
  x = Math.max(0, Math.min(1 - w, x));
  y = Math.max(0, Math.min(1 - h, y));
  return { x: round6(x), y: round6(y), w: round6(Math.min(w, 1 - x)), h: round6(Math.min(h, 1 - y)) };
}

export function regionToPixels(region, sourceSize) {
  const sw = Math.max(1, Math.round(Number(sourceSize?.[0]) || 1));
  const sh = Math.max(1, Math.round(Number(sourceSize?.[1]) || 1));
  const r = clampRegion(region);
  const x0 = Math.max(0, Math.min(sw - 1, Math.round(r.x * sw)));
  const y0 = Math.max(0, Math.min(sh - 1, Math.round(r.y * sh)));
  const x1 = Math.max(x0 + 1, Math.min(sw, Math.round((r.x + r.w) * sw)));
  const y1 = Math.max(y0 + 1, Math.min(sh, Math.round((r.y + r.h) * sh)));
  return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
}

export function pixelsToRegion(px, sourceSize) {
  const sw = Math.max(1, Math.round(Number(sourceSize?.[0]) || 1));
  const sh = Math.max(1, Math.round(Number(sourceSize?.[1]) || 1));
  const minW = Math.max(1, Math.ceil(sw * REGION_MIN_FRAC));
  const minH = Math.max(1, Math.ceil(sh * REGION_MIN_FRAC));
  let w = Math.round(Number(px?.w) || minW);
  let h = Math.round(Number(px?.h) || minH);
  w = Math.max(minW, Math.min(sw, w));
  h = Math.max(minH, Math.min(sh, h));
  let x = Math.round(Number(px?.x) || 0);
  let y = Math.round(Number(px?.y) || 0);
  x = Math.max(0, Math.min(sw - w, x));
  y = Math.max(0, Math.min(sh - h, y));
  return clampRegion({ x: x / sw, y: y / sh, w: w / sw, h: h / sh });
}

export function visibleSourceBox(sourceSize, cutSize, itemCrop = null, isSourceView = false) {
  if (isSourceView || !cutSize?.[0] || !cutSize?.[1] || !sourceSize?.[0] || !sourceSize?.[1]) {
    return { x: 0, y: 0, w: 1, h: 1 };
  }
  return cropWindow(sourceSize, cutSize, itemCrop || null);
}

export function viewerPointToSource(clientX, clientY, displayRect, visibleBox = { x: 0, y: 0, w: 1, h: 1 }) {
  if (!displayRect || displayRect.width <= 0 || displayRect.height <= 0) return null;
  const px = Math.max(0, Math.min(1, (clientX - displayRect.left) / displayRect.width));
  const py = Math.max(0, Math.min(1, (clientY - displayRect.top) / displayRect.height));
  return {
    x: round6(Math.max(0, Math.min(1, visibleBox.x + px * visibleBox.w))),
    y: round6(Math.max(0, Math.min(1, visibleBox.y + py * visibleBox.h))),
  };
}

export function sourceRegionToViewer(region, displayRect, visibleBox = { x: 0, y: 0, w: 1, h: 1 }) {
  if (!displayRect || displayRect.width <= 0 || displayRect.height <= 0) return null;
  const r = clampRegion(region);
  const left = ((r.x - visibleBox.x) / visibleBox.w) * displayRect.width;
  const top = ((r.y - visibleBox.y) / visibleBox.h) * displayRect.height;
  const width = (r.w / visibleBox.w) * displayRect.width;
  const height = (r.h / visibleBox.h) * displayRect.height;
  const clipped = r.x < visibleBox.x - 1e-4 || r.y < visibleBox.y - 1e-4
    || r.x + r.w > visibleBox.x + visibleBox.w + 1e-4 || r.y + r.h > visibleBox.y + visibleBox.h + 1e-4;
  return { left, top, width, height, clipped };
}

export function defaultRegionInView(visibleBox = { x: 0, y: 0, w: 1, h: 1 }) {
  return clampRegion({
    x: visibleBox.x + visibleBox.w * 0.25,
    y: visibleBox.y + visibleBox.h * 0.2,
    w: visibleBox.w * 0.5,
    h: visibleBox.h * 0.5,
  });
}

export function nudgeRegion(region, dxPx, dyPx, dwPx, dhPx, sourceSize, visibleBox = null) {
  const sw = Math.max(1, Math.round(Number(sourceSize?.[0]) || 1));
  const sh = Math.max(1, Math.round(Number(sourceSize?.[1]) || 1));
  const bounds = visibleBox || { x: 0, y: 0, w: 1, h: 1 };
  const minW = Math.max(REGION_MIN_FRAC, 1 / sw);
  const minH = Math.max(REGION_MIN_FRAC, 1 / sh);
  let { x, y, w, h } = clampRegion(region);
  w = Math.max(minW, Math.min(bounds.w, w + dwPx / sw));
  h = Math.max(minH, Math.min(bounds.h, h + dhPx / sh));
  x = Math.max(bounds.x, Math.min(bounds.x + bounds.w - w, x + dxPx / sw));
  y = Math.max(bounds.y, Math.min(bounds.y + bounds.h - h, y + dyPx / sh));
  return clampRegion({ x, y, w, h });
}

export function validateEditRange(inFrame, outFrame, totalFrames, fps = 24) {
  const total = Math.max(0, Math.round(Number(totalFrames) || 0));
  const a = Number(inFrame);
  const b = Number(outFrame);
  const minFrames = EDIT_MIN_SECONDS * fps;
  const maxFrames = EDIT_MAX_SECONDS * fps;
  if (!Number.isInteger(a) || !Number.isInteger(b)) {
    return { ok: false, in: a, out: b, frames: 0, seconds: 0, error: "In and Out must be whole frame numbers." };
  }
  if (total < minFrames) {
    return {
      ok: false, in: a, out: b, frames: Math.max(0, b - a), seconds: Math.max(0, b - a) / fps,
      error: `This take is ${(total / fps).toFixed(2)} s; prompt edits need at least ${EDIT_MIN_SECONDS} seconds.`,
    };
  }
  if (a < 0 || b > total || a >= b) {
    return {
      ok: false, in: a, out: b, frames: Math.max(0, b - a), seconds: Math.max(0, b - a) / fps,
      error: `Edit range must stay inside 0 to ${total} frames with In before Out.`,
    };
  }
  const frames = b - a;
  if (frames < minFrames || frames > maxFrames) {
    return {
      ok: false, in: a, out: b, frames, seconds: frames / fps,
      error: `Select between ${EDIT_MIN_SECONDS} and ${EDIT_MAX_SECONDS} seconds (${minFrames}–${maxFrames} frames).`,
    };
  }
  return { ok: true, in: a, out: b, frames, seconds: frames / fps, error: "" };
}

export function initialEditRange(rawRange, totalFrames, fps = 24) {
  const total = Math.max(0, Math.round(Number(totalFrames) || 0));
  const minFrames = EDIT_MIN_SECONDS * fps;
  const maxFrames = EDIT_MAX_SECONDS * fps;
  let a = Number.isInteger(rawRange?.a) ? rawRange.a : 0;
  let b = Number.isInteger(rawRange?.b) ? rawRange.b : total;
  a = Math.max(0, Math.min(total, a));
  b = Math.max(a, Math.min(total, b));
  let clamped = false;
  if (b - a > maxFrames) {
    b = a + maxFrames;
    clamped = true;
  } else if (b - a < minFrames && total >= minFrames) {
    b = Math.min(total, a + minFrames);
    a = Math.max(0, b - minFrames);
    clamped = true;
  }
  return { a, b, clamped };
}

export function outpaintLayout(outpaint, sourceSize) {
  const sw = Math.max(2, Math.round(Number(sourceSize?.[0]) || 2));
  const sh = Math.max(2, Math.round(Number(sourceSize?.[1]) || 2));
  const left = Math.max(0, Number(outpaint?.left) || 0);
  const right = Math.max(0, Number(outpaint?.right) || 0);
  const top = Math.max(0, Number(outpaint?.top) || 0);
  const bottom = Math.max(0, Number(outpaint?.bottom) || 0);
  let padLeft = left > 0 ? even(sw * left) : 0;
  let padRight = right > 0 ? even(sw * right) : 0;
  let padTop = top > 0 ? even(sh * top) : 0;
  let padBottom = bottom > 0 ? even(sh * bottom) : 0;
  if (left > 0 && padLeft === 0) padLeft = 2;
  if (right > 0 && padRight === 0) padRight = 2;
  if (top > 0 && padTop === 0) padTop = 2;
  if (bottom > 0 && padBottom === 0) padBottom = 2;
  const outWidth = even(sw + padLeft + padRight);
  const outHeight = even(sh + padTop + padBottom);
  return {
    srcWidth: sw, srcHeight: sh, outWidth, outHeight,
    padLeft, padRight: outWidth - sw - padLeft,
    padTop, padBottom: outHeight - sh - padTop,
  };
}

export function outpaintPresetForRatio(sourceSize, targetRatio) {
  const sw = Math.max(2, Number(sourceSize?.[0]) || 0);
  const sh = Math.max(2, Number(sourceSize?.[1]) || 0);
  const current = sw / sh;
  if (!Number.isFinite(targetRatio) || targetRatio <= 0) return null;
  if (Math.abs(current - targetRatio) < 0.02) return { left: 0, right: 0, top: 0, bottom: 0 };
  if (targetRatio > current) {
    const totalW = Math.min(MAX_OUTPAINT_AXIS_SUM, (targetRatio * sh - sw) / sw);
    const side = Math.min(MAX_OUTPAINT_PAD, round6(totalW / 2));
    return { left: side, right: side, top: 0, bottom: 0 };
  }
  const totalH = Math.min(MAX_OUTPAINT_AXIS_SUM, (sw / targetRatio - sh) / sh);
  const side = Math.min(MAX_OUTPAINT_PAD, round6(totalH / 2));
  return { left: 0, right: 0, top: side, bottom: side };
}

export function validateOutpaint(outpaint) {
  const sides = {};
  for (const key of ["left", "right", "top", "bottom"]) {
    const val = Number(outpaint?.[key] ?? 0);
    if (!Number.isFinite(val) || val < 0 || val > MAX_OUTPAINT_PAD) {
      return { ok: false, value: null, error: `Outpaint ${key} must be between 0% and 100%.` };
    }
    sides[key] = round6(val);
  }
  if (Math.max(sides.left, sides.right, sides.top, sides.bottom) < REGION_MIN_FRAC) {
    return { ok: false, value: null, error: "Set at least one outpaint margin of at least 1%." };
  }
  if (sides.left + sides.right > MAX_OUTPAINT_AXIS_SUM + 1e-6) {
    return { ok: false, value: null, error: "Left + right outpaint cannot exceed 150%." };
  }
  if (sides.top + sides.bottom > MAX_OUTPAINT_AXIS_SUM + 1e-6) {
    return { ok: false, value: null, error: "Top + bottom outpaint cannot exceed 150%." };
  }
  const feather = Number(outpaint?.feather ?? DEFAULT_FEATHER_PX);
  if (!Number.isFinite(feather) || feather < 0 || feather > MAX_FEATHER_PX) {
    return { ok: false, value: null, error: `Edge feather must be between 0 and ${MAX_FEATHER_PX} px.` };
  }
  sides.feather = Math.round(feather * 100) / 100;
  return { ok: true, value: sides, error: "" };
}

export function buildPromptEditPayload({
  take, inFrame, outFrame, totalFrames, prompt, scope = "whole",
  region = null, feather = DEFAULT_FEATHER_PX, cropRepaint = false,
  outpaint = null, first = null, fps = 24,
}) {
  const range = validateEditRange(inFrame, outFrame, totalFrames, fps);
  if (!range.ok) return { ok: false, edit: null, error: range.error };
  const text = String(prompt || "").trim();
  if (!text || text.length > 12000) {
    return { ok: false, edit: null, error: "Describe what should change (up to 12,000 characters)." };
  }
  const edit = { take, in: range.in, out: range.out, prompt: text };
  if (scope === "region") {
    const cleanFeather = Number(feather);
    if (!Number.isFinite(cleanFeather) || cleanFeather < 0 || cleanFeather > MAX_FEATHER_PX) {
      return { ok: false, edit: null, error: `Edge feather must be between 0 and ${MAX_FEATHER_PX} px.` };
    }
    const r = clampRegion(region);
    edit.region = { ...r, feather: Math.round(cleanFeather * 100) / 100 };
    if (cropRepaint) {
      if (first) return { ok: false, edit: null, error: "Remove the replacement first frame when using close-up crop repaint." };
      edit.region.crop_repaint = true;
    } else if (first) {
      edit.first = first;
    }
  } else if (scope === "outpaint") {
    if (first) return { ok: false, edit: null, error: "Remove the replacement first frame when using canvas outpaint." };
    const checked = validateOutpaint({ ...(outpaint || {}), feather });
    if (!checked.ok) return { ok: false, edit: null, error: checked.error };
    edit.outpaint = checked.value;
  } else if (first) {
    edit.first = first;
  }
  return { ok: true, edit, error: "" };
}
