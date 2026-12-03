// Post-render color grading panel and pure grade state helpers.
// Keeps all grading UI, .cube LUT management, and explicit FFmpeg rendered preview isolated from editor.js.

export const GRADE_DEFAULTS = Object.freeze({
  enabled: true,
  exposure: 0,
  contrast: 0,
  highlights: 0,
  shadows: 0,
  gamma: 0,
  temperature: 0,
  tint: 0,
  saturation: 0,
  vibrance: 0,
  lut_id: null,
  lut_strength: 1,
  grain: 0,
  grain_size: "medium",
  vignette: 0,
  sharpen: 0,
});

export const GRAIN_SIZE_OPTIONS = [
  ["fine", "Fine (35 mm)"],
  ["medium", "Medium"],
  ["coarse", "Coarse (16 mm)"],
];

export const GRADE_GROUPS = [
  {
    id: "tone",
    title: "Tone",
    controls: [
      { key: "exposure", label: "Exposure", min: -2, max: 2, step: 0.05, unit: "ev" },
      { key: "contrast", label: "Contrast", min: -1, max: 1, step: 0.02, unit: "pct" },
      { key: "highlights", label: "Highlights", min: -1, max: 1, step: 0.02, unit: "pct" },
      { key: "shadows", label: "Shadows", min: -1, max: 1, step: 0.02, unit: "pct" },
      { key: "gamma", label: "Midtones", min: -1, max: 1, step: 0.02, unit: "pct" },
    ],
  },
  {
    id: "color",
    title: "Color",
    controls: [
      { key: "temperature", label: "Temperature", min: -1, max: 1, step: 0.02, unit: "pct" },
      { key: "tint", label: "Tint", min: -1, max: 1, step: 0.02, unit: "pct" },
      { key: "saturation", label: "Saturation", min: -1, max: 1, step: 0.02, unit: "pct" },
      { key: "vibrance", label: "Vibrance", min: -1, max: 1, step: 0.02, unit: "pct" },
    ],
  },
  {
    id: "finish",
    title: "Film texture & optics",
    controls: [
      { key: "grain", label: "Film grain", min: 0, max: 1, step: 0.02, unit: "pos_pct" },
      { key: "vignette", label: "Vignette", min: 0, max: 1, step: 0.02, unit: "pos_pct" },
      { key: "sharpen", label: "Sharpen", min: 0, max: 1, step: 0.02, unit: "pos_pct" },
    ],
  },
];

const CONTROL_MAP = new Map(
  GRADE_GROUPS.flatMap((group) => group.controls.map((ctrl) => [ctrl.key, ctrl])).concat([
    ["lut_strength", { key: "lut_strength", label: "LUT strength", min: 0, max: 1, step: 0.05, unit: "pos_pct" }],
  ]),
);

const NUMERIC_KEYS = [
  "exposure", "contrast", "highlights", "shadows", "gamma",
  "temperature", "tint", "saturation", "vibrance",
  "lut_strength", "grain", "vignette", "sharpen",
];

function clampNumber(value, min, max, fallback) {
  const num = Number(value);
  if (!Number.isFinite(num)) return fallback;
  const clamped = Math.max(min, Math.min(max, num));
  const rounded = Math.round(clamped * 10000) / 10000;
  return Object.is(rounded, -0) ? 0 : rounded;
}

export function normalizeGrade(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const luts = Array.isArray(src.luts) ? src.luts.filter((item) => item && typeof item.id === "string") : [];
  const out = {
    enabled: typeof src.enabled === "boolean" ? src.enabled : true,
    lut_id: typeof src.lut_id === "string" && luts.some((item) => item.id === src.lut_id) ? src.lut_id : null,
    grain_size: GRAIN_SIZE_OPTIONS.some(([value]) => value === src.grain_size) ? src.grain_size : "medium",
    luts: luts.map((item) => ({ ...item })),
  };
  for (const key of NUMERIC_KEYS) {
    const ctrl = CONTROL_MAP.get(key);
    out[key] = clampNumber(src[key] ?? GRADE_DEFAULTS[key], ctrl.min, ctrl.max, GRADE_DEFAULTS[key]);
  }
  return out;
}

export function activeLut(grade) {
  if (!grade || typeof grade !== "object" || !grade.lut_id) return null;
  const luts = Array.isArray(grade.luts) ? grade.luts : [];
  return luts.find((item) => item && item.id === grade.lut_id) || null;
}

export function isGradeNeutral(raw) {
  const g = normalizeGrade(raw);
  for (const key of NUMERIC_KEYS) {
    if (key === "lut_strength") continue;
    if (Math.abs(g[key] - GRADE_DEFAULTS[key]) > 1e-6) return false;
  }
  const lut = activeLut(g);
  if (lut && g.lut_strength > 1e-6) return false;
  return true;
}

export function isGradeActive(raw) {
  if (!raw || typeof raw !== "object") return false;
  const g = normalizeGrade(raw);
  if (!g.enabled) return false;
  return !isGradeNeutral(g);
}

export function formatGradeValue(key, value) {
  const ctrl = CONTROL_MAP.get(key);
  const num = Number(value) || 0;
  if (!ctrl) return String(num);
  if (ctrl.unit === "ev") {
    if (Math.abs(num) < 1e-6) return "0.00 EV";
    return (num > 0 ? "+" : "") + num.toFixed(2) + " EV";
  }
  const pct = Math.round(num * 100);
  if (ctrl.unit === "pos_pct") return pct + "%";
  if (pct === 0) return "0";
  return (pct > 0 ? "+" : "") + pct + "%";
}

export function summarizeGrade(raw) {
  if (!isGradeActive(raw)) return "";
  const g = normalizeGrade(raw);
  const parts = [];
  const colorKeys = ["exposure", "contrast", "highlights", "shadows", "gamma", "temperature", "tint", "saturation", "vibrance"];
  if (colorKeys.some((key) => Math.abs(g[key]) > 1e-6)) parts.push("color adjustments");
  const lut = activeLut(g);
  if (lut && g.lut_strength > 1e-6) {
    parts.push("LUT " + (lut.name || lut.file) + " (" + Math.round(g.lut_strength * 100) + "%)");
  }
  if (g.grain > 1e-6) parts.push("film grain");
  if (g.vignette > 1e-6) parts.push("vignette");
  if (g.sharpen > 1e-6) parts.push("sharpen");
  return parts.join(", ");
}

export function gradeFingerprint(raw) {
  const g = normalizeGrade(raw);
  const payload = { ...g, luts: g.luts.map((item) => item.id) };
  return JSON.stringify(payload);
}

export function buildPreviewPayload({ mode = "frame", frame = 0, clipId = null, range = null, grade = null }) {
  const body = {
    mode: mode === "clip" ? "clip" : "frame",
    frame: Math.max(0, Math.round(Number(frame) || 0)),
    compare: mode !== "clip",
    grade: grade ? normalizeGrade(grade) : null,
  };
  if (clipId) body.clip_id = clipId;
  if (mode === "clip" && range && Number.isInteger(range.a) && Number.isInteger(range.b) && range.b > range.a) {
    body.range = { from: range.a, to: range.b };
  }
  return body;
}

export function compactGradeForProject(grade) {
  const normalized = normalizeGrade(grade);
  const allDefault =
    normalized.enabled === GRADE_DEFAULTS.enabled
    && normalized.lut_id === null
    && normalized.grain_size === GRADE_DEFAULTS.grain_size
    && normalized.luts.length === 0
    && NUMERIC_KEYS.every((key) => Math.abs(normalized[key] - GRADE_DEFAULTS[key]) <= 1e-6);
  return allDefault ? null : normalized;
}

// Per-session preview UI state (kept outside project.json).
const previewState = {
  folder: null,
  busy: false,
  mode: null,       // "frame" | "clip"
  compareView: "graded", // "graded" | "original" | "split"
  splitPct: 50,
  result: null,
  fingerprint: "",
  frame: null,
  clipId: null,
  error: "",
};

export function resetGradePreviewState(folder = null) {
  previewState.folder = folder;
  previewState.busy = false;
  previewState.mode = null;
  previewState.result = null;
  previewState.fingerprint = "";
  previewState.frame = null;
  previewState.clipId = null;
  previewState.error = "";
}

function lutBadgeText(lut) {
  if (!lut) return "";
  return lut.kind === "1d" ? lut.size + " 1D" : lut.size + "³ 3D";
}

function groupChangedCount(group, grade) {
  let count = 0;
  for (const ctrl of group.controls) {
    if (Math.abs(grade[ctrl.key] - GRADE_DEFAULTS[ctrl.key]) > 1e-6) count++;
  }
  return count;
}

export function renderGradeTab(panel, ctx) {
  if (previewState.folder !== ctx.folder) resetGradePreviewState(ctx.folder);

  const project = ctx.project;
  const grade = normalizeGrade(project.grade);
  let dragCheckpointed = false;

  const writeGrade = (mutator, { rerender = false, recordUndo = true } = {}) => {
    if (recordUndo) ctx.checkpoint();
    const next = normalizeGrade(project.grade);
    mutator(next);
    const stored = compactGradeForProject(next);
    if (stored) project.grade = stored;
    else delete project.grade;
    ctx.save();
    if (rerender) {
      ctx.renderInspector();
    } else {
      syncStatusUI();
    }
  };

  // --- Header ---
  const head = document.createElement("div");
  head.className = "inspector-head";
  const headRow = document.createElement("div");
  headRow.className = "grade-head-row";
  const title = document.createElement("h2");
  title.textContent = "Color grade";
  const pill = document.createElement("span");
  pill.className = "grade-pill";
  headRow.append(title, pill);

  const about = document.createElement("p");
  about.className = "status";
  about.textContent = "Post-render look applied during export and rendered preview. Source takes stay untouched.";

  const controlsRow = document.createElement("div");
  controlsRow.className = "grade-head-controls";
  const enableLabel = document.createElement("label");
  enableLabel.className = "check";
  const enableBox = document.createElement("input");
  enableBox.type = "checkbox";
  enableBox.checked = grade.enabled;
  enableBox.addEventListener("change", () => {
    writeGrade((g) => { g.enabled = enableBox.checked; }, { rerender: true });
  });
  const enableText = document.createElement("span");
  enableText.textContent = "Apply grade";
  enableLabel.append(enableBox, enableText);

  const resetBtn = document.createElement("button");
  resetBtn.type = "button";
  resetBtn.className = "quiet small";
  resetBtn.textContent = "Reset controls";
  resetBtn.title = "Reset adjustments, LUT selection, and grain to neutral (keeps uploaded LUT files)";
  resetBtn.addEventListener("click", () => {
    writeGrade((g) => {
      for (const key of NUMERIC_KEYS) g[key] = GRADE_DEFAULTS[key];
      g.lut_id = null;
      g.grain_size = GRADE_DEFAULTS.grain_size;
      g.enabled = true;
    }, { rerender: true });
  });
  controlsRow.append(enableLabel, resetBtn);
  head.append(headRow, about, controlsRow);

  // --- Rendered Preview section ---
  const previewSec = document.createElement("section");
  previewSec.className = "grade-preview-section";
  previewSec.setAttribute("aria-label", "Rendered grade preview");

  const previewActions = document.createElement("div");
  previewActions.className = "grade-preview-actions";

  const renderFrameBtn = document.createElement("button");
  renderFrameBtn.type = "button";
  renderFrameBtn.className = "primary small";
  renderFrameBtn.textContent = previewState.busy && previewState.mode === "frame" ? "Rendering frame…" : "Render frame";

  const hasRange = Boolean(ctx.range && ctx.range.b > ctx.range.a);
  const renderClipBtn = document.createElement("button");
  renderClipBtn.type = "button";
  renderClipBtn.className = "quiet small";
  renderClipBtn.textContent = previewState.busy && previewState.mode === "clip"
    ? "Rendering clip…"
    : hasRange ? "Render marked range" : "Render 3 s clip";

  renderFrameBtn.disabled = previewState.busy;
  renderClipBtn.disabled = previewState.busy;

  const runPreview = async (mode) => {
    if (previewState.busy) return;
    previewState.busy = true;
    previewState.mode = mode;
    previewState.error = "";
    ctx.renderInspector();
    try {
      await ctx.flush();
      if (!ctx.isCurrent()) return;
      const targetClipId = ctx.sourceClipId || null;
      const targetFrame = ctx.currentFrame;
      const currentGrade = normalizeGrade(project.grade);
      const payload = buildPreviewPayload({
        mode,
        frame: targetFrame,
        clipId: targetClipId,
        range: targetClipId ? null : ctx.range,
        grade: currentGrade,
      });
      const res = await ctx.postJson("/project/" + ctx.folder + "/grade/preview", payload);
      if (previewState.folder !== ctx.folder) return;
      previewState.result = res;
      previewState.fingerprint = gradeFingerprint(currentGrade);
      previewState.frame = res.frame ?? targetFrame;
      previewState.clipId = targetClipId;
      if (res.mode === "frame" && !res.raw_filename) previewState.compareView = "graded";
    } catch (error) {
      if (ctx.isCurrent()) {
        previewState.error = error.message || "Preview render failed.";
        ctx.toast(previewState.error, true);
      }
    } finally {
      if (ctx.isCurrent()) {
        previewState.busy = false;
        ctx.renderInspector();
      }
    }
  };

  renderFrameBtn.addEventListener("click", () => runPreview("frame"));
  renderClipBtn.addEventListener("click", () => runPreview("clip"));
  previewActions.append(renderFrameBtn, renderClipBtn);

  const stage = document.createElement("div");
  stage.className = "grade-preview-stage";
  const staleBanner = document.createElement("p");
  staleBanner.className = "grade-stale";
  staleBanner.hidden = true;
  const previewMeta = document.createElement("p");
  previewMeta.className = "grade-preview-meta";

  const res = previewState.result;
  if (previewState.error) {
    const empty = document.createElement("p");
    empty.className = "grade-preview-empty status danger";
    empty.textContent = previewState.error;
    stage.append(empty);
  } else if (!res) {
    const empty = document.createElement("p");
    empty.className = "grade-preview-empty";
    empty.textContent = "Click Render frame or Render clip to inspect the exact FFmpeg grading pipeline before exporting.";
    stage.append(empty);
  } else if (res.mode === "clip") {
    const wrap = document.createElement("div");
    wrap.className = "grade-preview-frame";
    const video = document.createElement("video");
    video.controls = true;
    video.playsInline = true;
    video.loop = true;
    video.src = ctx.viewUrl(res.filename, res.subfolder) + "&t=" + Date.now();
    wrap.append(video);
    stage.append(wrap);
    previewMeta.textContent = "FFmpeg clip preview · " + (res.seconds || 0) + " s"
      + (res.summary ? " · " + res.summary : " · neutral");
  } else {
    const gradedUrl = ctx.viewUrl(res.filename, res.subfolder);
    const rawUrl = res.raw_filename ? ctx.viewUrl(res.raw_filename, res.subfolder) : null;
    if (previewState.compareView === "split" && rawUrl) {
      const splitWrap = document.createElement("div");
      splitWrap.className = "grade-split-wrap";
      const baseImg = document.createElement("img");
      baseImg.src = rawUrl;
      baseImg.alt = "Original ungraded frame";
      const overlay = document.createElement("div");
      overlay.className = "grade-split-overlay";
      const topImg = document.createElement("img");
      topImg.src = gradedUrl;
      topImg.alt = "Graded frame";
      overlay.append(topImg);
      const line = document.createElement("div");
      line.className = "grade-split-line";
      const tags = document.createElement("div");
      tags.className = "grade-split-tags";
      tags.innerHTML = "<span>Original</span><span>Graded</span>";
      const slider = document.createElement("input");
      slider.type = "range";
      slider.min = "0";
      slider.max = "100";
      slider.value = String(previewState.splitPct);
      slider.className = "grade-split-range";
      slider.setAttribute("aria-label", "Before and after split position");
      const updateSplit = () => {
        const pct = Number(slider.value);
        previewState.splitPct = pct;
        overlay.style.clipPath = "inset(0 0 0 " + pct + "%)";
        line.style.left = pct + "%";
      };
      slider.addEventListener("input", updateSplit);
      updateSplit();
      splitWrap.append(baseImg, overlay, line, tags, slider);
      stage.append(splitWrap);
    } else {
      const wrap = document.createElement("div");
      wrap.className = "grade-preview-frame";
      const img = document.createElement("img");
      img.src = previewState.compareView === "original" && rawUrl ? rawUrl : gradedUrl;
      img.alt = previewState.compareView === "original" ? "Original ungraded frame" : "FFmpeg graded preview frame";
      wrap.append(img);
      stage.append(wrap);
    }
    previewMeta.textContent = "FFmpeg frame " + ctx.timecode(res.frame || 0)
      + (res.source === "clip" ? " (clip)" : " (timeline)")
      + (res.summary ? " · " + res.summary : " · neutral");
  }

  previewSec.append(previewActions, stage);

  if (res && res.mode === "frame") {
    const bar = document.createElement("div");
    bar.className = "grade-preview-bar";
    if (res.raw_filename) {
      const switcher = document.createElement("div");
      switcher.className = "grade-compare-switch";
      switcher.setAttribute("role", "group");
      switcher.setAttribute("aria-label", "Preview comparison view");
      for (const [modeId, label] of [["graded", "Graded"], ["original", "Original"], ["split", "Split"]]) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.textContent = label;
        btn.setAttribute("aria-pressed", String(previewState.compareView === modeId));
        btn.addEventListener("click", () => {
          previewState.compareView = modeId;
          ctx.renderInspector();
        });
        switcher.append(btn);
      }
      bar.append(switcher);
    }
    if (ctx.openLightbox) {
      const expand = document.createElement("button");
      expand.type = "button";
      expand.className = "quiet small";
      expand.textContent = "Full size";
      expand.addEventListener("click", () => {
        const url = previewState.compareView === "original" && res.raw_filename
          ? ctx.viewUrl(res.raw_filename, res.subfolder)
          : ctx.viewUrl(res.filename, res.subfolder);
        ctx.openLightbox(url, "Graded preview · " + ctx.timecode(res.frame || 0));
      });
      bar.append(expand);
    }
    previewSec.append(bar);
  }
  previewSec.append(staleBanner, previewMeta);

  // --- Helper for building slider rows ---
  const sliderOutputs = new Map();
  const sectionFilled = new Map();

  function buildSliderRow(ctrl, currentVal, onUpdate, { disabled = false } = {}) {
    const wrap = document.createElement("div");
    wrap.className = "grade-slider";
    const rowHead = document.createElement("div");
    rowHead.className = "grade-slider-head";
    const id = "grade_" + ctrl.key;
    const lbl = document.createElement("label");
    lbl.htmlFor = id;
    lbl.textContent = ctrl.label;

    const valWrap = document.createElement("span");
    valWrap.className = "grade-slider-val";
    const out = document.createElement("output");
    out.htmlFor = id;
    out.textContent = formatGradeValue(ctrl.key, currentVal);
    out.classList.toggle("changed", Math.abs(currentVal - GRADE_DEFAULTS[ctrl.key]) > 1e-6);

    const resetOne = document.createElement("button");
    resetOne.type = "button";
    resetOne.className = "grade-slider-reset";
    resetOne.textContent = "↺";
    resetOne.title = "Reset " + ctrl.label.toLowerCase();
    resetOne.setAttribute("aria-label", "Reset " + ctrl.label.toLowerCase());
    resetOne.hidden = Math.abs(currentVal - GRADE_DEFAULTS[ctrl.key]) <= 1e-6;

    const input = document.createElement("input");
    input.id = id;
    input.type = "range";
    input.min = String(ctrl.min);
    input.max = String(ctrl.max);
    input.step = String(ctrl.step);
    input.value = String(currentVal);
    input.disabled = disabled;

    const applyValue = (nextVal, { fromReset = false } = {}) => {
      const num = clampNumber(nextVal, ctrl.min, ctrl.max, GRADE_DEFAULTS[ctrl.key]);
      input.value = String(num);
      out.textContent = formatGradeValue(ctrl.key, num);
      const changed = Math.abs(num - GRADE_DEFAULTS[ctrl.key]) > 1e-6;
      out.classList.toggle("changed", changed);
      resetOne.hidden = !changed;
      const shouldCheckpoint = fromReset || !dragCheckpointed;
      if (!fromReset) dragCheckpointed = true;
      onUpdate(num, shouldCheckpoint);
    };

    input.addEventListener("pointerdown", () => { dragCheckpointed = false; });
    input.addEventListener("change", () => { dragCheckpointed = false; });
    input.addEventListener("input", () => applyValue(input.value));
    input.addEventListener("dblclick", () => applyValue(GRADE_DEFAULTS[ctrl.key], { fromReset: true }));
    resetOne.addEventListener("click", () => applyValue(GRADE_DEFAULTS[ctrl.key], { fromReset: true }));

    sliderOutputs.set(ctrl.key, { out, resetOne, input });
    valWrap.append(resetOne, out);
    rowHead.append(lbl, valWrap);
    wrap.append(rowHead, input);
    return wrap;
  }

  // --- Tone & Color sections ---
  const groupSections = [];
  for (const group of GRADE_GROUPS.slice(0, 2)) {
    const details = document.createElement("details");
    details.className = "section";
    details.open = true;
    const summary = document.createElement("summary");
    summary.textContent = group.title;
    const filled = document.createElement("span");
    filled.className = "filled";
    summary.append(filled);
    sectionFilled.set(group.id, { el: filled, group });
    details.append(summary);
    for (const ctrl of group.controls) {
      details.append(buildSliderRow(ctrl, grade[ctrl.key], (val, recordUndo) => {
        writeGrade((g) => { g[ctrl.key] = val; }, { recordUndo });
      }));
    }
    groupSections.push(details);
  }

  // --- .cube LUT section ---
  const lutSection = document.createElement("details");
  lutSection.className = "section";
  lutSection.open = true;
  const lutSummary = document.createElement("summary");
  lutSummary.textContent = "LUT (.cube)";
  const lutFilled = document.createElement("span");
  lutFilled.className = "filled";
  lutSummary.append(lutFilled);
  lutSection.append(lutSummary);

  const lutToolbar = document.createElement("div");
  lutToolbar.className = "grade-lut-toolbar";

  const lutSelect = document.createElement("select");
  lutSelect.setAttribute("aria-label", "Active .cube LUT");
  const noneOpt = document.createElement("option");
  noneOpt.value = "";
  noneOpt.textContent = grade.luts.length ? "None (no LUT)" : "No .cube LUT uploaded";
  lutSelect.append(noneOpt);
  for (const lut of grade.luts) {
    const opt = document.createElement("option");
    opt.value = lut.id;
    opt.textContent = lut.name + " (" + lutBadgeText(lut) + ")";
    opt.selected = lut.id === grade.lut_id;
    lutSelect.append(opt);
  }
  lutSelect.addEventListener("change", () => {
    const chosen = lutSelect.value || null;
    writeGrade((g) => { g.lut_id = chosen; }, { rerender: true });
  });

  const lutFile = document.createElement("input");
  lutFile.type = "file";
  lutFile.accept = ".cube";
  lutFile.hidden = true;

  const uploadBtn = document.createElement("button");
  uploadBtn.type = "button";
  uploadBtn.className = "quiet small";
  uploadBtn.textContent = "Upload .cube";
  uploadBtn.addEventListener("click", () => lutFile.click());

  lutFile.addEventListener("change", async () => {
    const file = lutFile.files?.[0];
    lutFile.value = "";
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".cube")) {
      ctx.toast("Choose a .cube LUT file.", true);
      return;
    }
    uploadBtn.disabled = true;
    uploadBtn.textContent = "Uploading…";
    try {
      await ctx.flush();
      if (!ctx.isCurrent()) return;
      const form = new FormData();
      form.append("file", file, file.name);
      form.append("activate", "true");
      const res = await ctx.api("/project/" + ctx.folder + "/grade/lut?client=" + encodeURIComponent(ctx.clientId), {
        method: "POST",
        body: form,
      });
      if (!await ctx.acceptProject(res.project)) return;
      ctx.toast("Loaded LUT " + res.lut.name + " (" + lutBadgeText(res.lut) + ").");
    } catch (error) {
      if (ctx.isCurrent()) ctx.toast(error.message || "Could not upload .cube LUT.", true);
    } finally {
      uploadBtn.disabled = false;
      uploadBtn.textContent = "Upload .cube";
    }
  });

  lutToolbar.append(lutSelect, uploadBtn, lutFile);
  lutSection.append(lutToolbar);

  const strengthCtrl = CONTROL_MAP.get("lut_strength");
  lutSection.append(buildSliderRow(
    strengthCtrl,
    grade.lut_strength,
    (val, recordUndo) => writeGrade((g) => { g.lut_strength = val; }, { recordUndo }),
    { disabled: !grade.lut_id },
  ));

  if (grade.luts.length) {
    const list = document.createElement("div");
    list.className = "grade-lut-list";
    for (const lut of grade.luts) {
      const item = document.createElement("div");
      item.className = "grade-lut-item" + (lut.id === grade.lut_id ? " selected" : "");
      const info = document.createElement("div");
      info.className = "grade-lut-info";
      const nameEl = document.createElement("strong");
      nameEl.textContent = lut.name;
      const metaEl = document.createElement("small");
      metaEl.textContent = [lutBadgeText(lut), lut.title && lut.title !== lut.name ? lut.title : ""].filter(Boolean).join(" · ");
      info.append(nameEl, metaEl);

      const useBtn = document.createElement("button");
      useBtn.type = "button";
      useBtn.className = "quiet small";
      useBtn.textContent = lut.id === grade.lut_id ? "Active" : "Use";
      useBtn.disabled = lut.id === grade.lut_id;
      useBtn.addEventListener("click", () => {
        writeGrade((g) => { g.lut_id = lut.id; g.enabled = true; }, { rerender: true });
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "quiet small";
      delBtn.textContent = "Remove";
      delBtn.addEventListener("click", async () => {
        delBtn.disabled = true;
        try {
          await ctx.flush();
          if (!ctx.isCurrent()) return;
          const res = await ctx.api("/project/" + ctx.folder + "/grade/lut/" + encodeURIComponent(lut.id) + "?client=" + encodeURIComponent(ctx.clientId), {
            method: "DELETE",
          });
          if (!await ctx.acceptProject(res.project)) return;
          ctx.toast("Removed LUT " + lut.name + ".");
        } catch (error) {
          delBtn.disabled = false;
          if (ctx.isCurrent()) ctx.toast(error.message || "Could not remove LUT.", true);
        }
      });

      item.append(info, useBtn, delBtn);
      list.append(item);
    }
    lutSection.append(list);
  }
  const lutHint = document.createElement("p");
  lutHint.className = "hint";
  lutHint.textContent = "Upload validated 3D or 1D Adobe .cube LUTs. Files stay inside the project folder and travel with project zip archives.";
  lutSection.append(lutHint);

  // --- Film texture & optics section ---
  const finishGroup = GRADE_GROUPS[2];
  const finishSection = document.createElement("details");
  finishSection.className = "section";
  finishSection.open = true;
  const finishSummary = document.createElement("summary");
  finishSummary.textContent = finishGroup.title;
  const finishFilled = document.createElement("span");
  finishFilled.className = "filled";
  finishSummary.append(finishFilled);
  sectionFilled.set(finishGroup.id, { el: finishFilled, group: finishGroup });
  finishSection.append(finishSummary);

  finishSection.append(buildSliderRow(finishGroup.controls[0], grade.grain, (val, recordUndo) => {
    writeGrade((g) => { g.grain = val; }, { recordUndo });
  }));

  const grainChoice = document.createElement("label");
  grainChoice.className = "choice";
  const grainLabel = document.createElement("span");
  grainLabel.textContent = "Grain texture";
  const grainSelect = document.createElement("select");
  for (const [value, label] of GRAIN_SIZE_OPTIONS) {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = label;
    opt.selected = value === grade.grain_size;
    grainSelect.append(opt);
  }
  grainSelect.addEventListener("change", () => {
    writeGrade((g) => { g.grain_size = grainSelect.value; });
  });
  grainChoice.append(grainLabel, grainSelect);
  finishSection.append(grainChoice);

  for (const ctrl of finishGroup.controls.slice(1)) {
    finishSection.append(buildSliderRow(ctrl, grade[ctrl.key], (val, recordUndo) => {
      writeGrade((g) => { g[ctrl.key] = val; }, { recordUndo });
    }));
  }

  function syncStatusUI() {
    const current = normalizeGrade(project.grade);
    const active = isGradeActive(current);
    const neutral = isGradeNeutral(current);
    pill.className = "grade-pill" + (active ? " active" : !current.enabled && !neutral ? " bypassed" : "");
    pill.textContent = active ? "Active" : !current.enabled && !neutral ? "Bypassed" : "Neutral";
    resetBtn.disabled = neutral && current.enabled;
    const lut = activeLut(current);
    lutFilled.textContent = lut ? lut.name + " · " + Math.round(current.lut_strength * 100) + "%" : "";
    for (const { el, group } of sectionFilled.values()) {
      const n = groupChangedCount(group, current);
      el.textContent = n ? n + " adjusted" : "";
    }
    const gradeTab = document.querySelector('#inspTabs .insp-tab[data-tab="grade"]');
    if (gradeTab) {
      let badge = gradeTab.querySelector(".insp-count");
      if (active) {
        if (!badge) {
          badge = document.createElement("span");
          badge.className = "insp-count";
          gradeTab.append(badge);
        }
        badge.textContent = "On";
      } else if (badge) {
        badge.remove();
      }
    }
    if (previewState.result) {
      const fpChanged = gradeFingerprint(current) !== previewState.fingerprint;
      const frameChanged = previewState.result.mode === "frame"
        && (previewState.frame !== ctx.currentFrame || previewState.clipId !== (ctx.sourceClipId || null));
      staleBanner.hidden = !(fpChanged || frameChanged);
      if (fpChanged && frameChanged) {
        staleBanner.textContent = "Grade settings and playhead changed — render preview again to inspect.";
      } else if (fpChanged) {
        staleBanner.textContent = "Grade settings changed — click Render frame or Render clip to update.";
      } else if (frameChanged) {
        staleBanner.textContent = "Playhead moved — click Render frame to preview this frame.";
      }
    }
  }

  syncStatusUI();
  panel.replaceChildren(head, previewSec, ...groupSections, lutSection, finishSection);
}
