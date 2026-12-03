// Timeline captions helpers: presets, frame timing, SRT helpers, and viewer preview styling.

export const CAPTION_FPS = 24;

export const CAPTION_PRESETS = {
  classic: {
    id: "classic",
    label: "Classic",
    description: "Crisp white text with dark outline and subtle shadow.",
    font_kind: "sans_bold",
    text_color: "#ffffff",
    stroke_color: "#111318",
    stroke_ratio: 0.085,
    shadow_color: "rgba(0, 0, 0, 0.8)",
    shadow_offset: [0, 0.06],
    box_color: null,
    box_radius: 0,
    box_pad_x: 0,
    box_pad_y: 0,
    accent_color: null,
    uppercase: false,
    size_scale: 1.0,
    line_spacing: 1.24,
  },
  box: {
    id: "box",
    label: "Boxed",
    description: "White text inside a translucent dark pill for busy scenes.",
    font_kind: "sans_regular",
    text_color: "#f8fafc",
    stroke_color: null,
    stroke_ratio: 0,
    shadow_color: null,
    shadow_offset: [0, 0],
    box_color: "rgba(11, 14, 20, 0.8)",
    box_radius: 0.28,
    box_pad_x: 0.48,
    box_pad_y: 0.26,
    accent_color: null,
    uppercase: false,
    size_scale: 0.96,
    line_spacing: 1.26,
  },
  cinema: {
    id: "cinema",
    label: "Cinema",
    description: "Warm ivory lettering with soft shadow in a restrained size.",
    font_kind: "serif",
    text_color: "#f7f1de",
    stroke_color: "rgba(13, 12, 9, 0.72)",
    stroke_ratio: 0.045,
    shadow_color: "rgba(0, 0, 0, 0.85)",
    shadow_offset: [0, 0.075],
    box_color: null,
    box_radius: 0,
    box_pad_x: 0,
    box_pad_y: 0,
    accent_color: null,
    uppercase: false,
    size_scale: 0.92,
    line_spacing: 1.28,
  },
  bold: {
    id: "bold",
    label: "Bold Social",
    description: "High-contrast uppercase gold lettering with heavy dark stroke.",
    font_kind: "sans_bold",
    text_color: "#ffe44d",
    stroke_color: "#0a0a0c",
    stroke_ratio: 0.125,
    shadow_color: "rgba(0, 0, 0, 0.9)",
    shadow_offset: [0.04, 0.085],
    box_color: null,
    box_radius: 0,
    box_pad_x: 0,
    box_pad_y: 0,
    accent_color: null,
    uppercase: true,
    size_scale: 1.12,
    line_spacing: 1.18,
  },
  minimal: {
    id: "minimal",
    label: "Minimal",
    description: "Quiet clean sans captions with soft dark backing.",
    font_kind: "sans_regular",
    text_color: "#eef2f6",
    stroke_color: null,
    stroke_ratio: 0,
    shadow_color: "rgba(0, 0, 0, 0.7)",
    shadow_offset: [0, 0.05],
    box_color: "rgba(15, 20, 28, 0.52)",
    box_radius: 0.2,
    box_pad_x: 0.36,
    box_pad_y: 0.18,
    accent_color: null,
    uppercase: false,
    size_scale: 0.86,
    line_spacing: 1.24,
  },
  highlight: {
    id: "highlight",
    label: "Accent Bar",
    description: "Dark editorial card with a warm gold left accent stripe.",
    font_kind: "sans_bold",
    text_color: "#ffffff",
    stroke_color: null,
    stroke_ratio: 0,
    shadow_color: null,
    shadow_offset: [0, 0],
    box_color: "rgba(17, 22, 33, 0.87)",
    box_radius: 0.18,
    box_pad_x: 0.56,
    box_pad_y: 0.28,
    accent_color: "#f5b942",
    uppercase: false,
    size_scale: 0.96,
    line_spacing: 1.25,
  },
  broadcast: {
    id: "broadcast",
    label: "Broadcast",
    description: "High-legibility closed-caption monospace bar on solid jet black.",
    font_kind: "mono",
    text_color: "#f3f5f8",
    stroke_color: null,
    stroke_ratio: 0,
    shadow_color: null,
    shadow_offset: [0, 0],
    box_color: "rgba(5, 6, 8, 0.94)",
    box_radius: 0.08,
    box_pad_x: 0.46,
    box_pad_y: 0.24,
    accent_color: null,
    uppercase: false,
    size_scale: 0.92,
    line_spacing: 1.24,
  },
  paper: {
    id: "paper",
    label: "Editorial Light",
    description: "Deep ink lettering on a warm light card for dark footage.",
    font_kind: "sans_bold",
    text_color: "#12161f",
    stroke_color: null,
    stroke_ratio: 0,
    shadow_color: null,
    shadow_offset: [0, 0],
    box_color: "rgba(244, 241, 234, 0.92)",
    box_radius: 0.24,
    box_pad_x: 0.48,
    box_pad_y: 0.24,
    accent_color: null,
    uppercase: false,
    size_scale: 0.94,
    line_spacing: 1.24,
  },
  signal: {
    id: "signal",
    label: "Cyber Signal",
    description: "Uppercase ice-cyan display captions with deep navy outline.",
    font_kind: "sans_bold",
    text_color: "#7ef9ff",
    stroke_color: "#081424",
    stroke_ratio: 0.105,
    shadow_color: "rgba(2, 8, 18, 0.88)",
    shadow_offset: [0, 0.07],
    box_color: null,
    box_radius: 0,
    box_pad_x: 0,
    box_pad_y: 0,
    accent_color: null,
    uppercase: true,
    size_scale: 1.04,
    line_spacing: 1.2,
  },
  amber: {
    id: "amber",
    label: "Warm Subtitle",
    description: "Classic soft amber film lettering with thin dark edge.",
    font_kind: "sans_regular",
    text_color: "#f3cf7a",
    stroke_color: "rgba(24, 17, 8, 0.8)",
    stroke_ratio: 0.06,
    shadow_color: "rgba(0, 0, 0, 0.84)",
    shadow_offset: [0, 0.065],
    box_color: null,
    box_radius: 0,
    box_pad_x: 0,
    box_pad_y: 0,
    accent_color: null,
    uppercase: false,
    size_scale: 0.98,
    line_spacing: 1.25,
  },
  slate: {
    id: "slate",
    label: "Slate Banner",
    description: "Frosted slate-blue documentary banner with a teal left stripe.",
    font_kind: "sans_regular",
    text_color: "#e8eef7",
    stroke_color: null,
    stroke_ratio: 0,
    shadow_color: null,
    shadow_offset: [0, 0],
    box_color: "rgba(28, 42, 60, 0.88)",
    box_radius: 0.16,
    box_pad_x: 0.54,
    box_pad_y: 0.26,
    accent_color: "#4fd1c5",
    uppercase: false,
    size_scale: 0.94,
    line_spacing: 1.25,
  },
};

export const CAPTION_POSITIONS = [
  ["bottom", "Bottom"],
  ["middle", "Middle"],
  ["top", "Top"],
];

export const DEFAULT_CAPTION_STYLE = {
  preset: "classic",
  font: null,
  size: 1.0,
  position: "bottom",
  margin: 0.08,
};

export function defaultCaptions() {
  return {
    enabled: true,
    burn_in: true,
    style: { ...DEFAULT_CAPTION_STYLE },
    cues: [],
  };
}

export function normalizeStyle(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const preset = CAPTION_PRESETS[src.preset] ? src.preset : "classic";
  const position = ["bottom", "middle", "top"].includes(src.position) ? src.position : "bottom";
  const size = Math.max(0.5, Math.min(2.0, Number.isFinite(Number(src.size)) ? Number(src.size) : 1.0));
  const margin = Math.max(0.02, Math.min(0.25, Number.isFinite(Number(src.margin)) ? Number(src.margin) : 0.08));
  const font = src.font && typeof src.font === "object" && typeof src.font.file === "string" && typeof src.font.subfolder === "string"
    ? src.font : null;
  return { preset, font, size: Math.round(size * 100) / 100, position, margin: Math.round(margin * 1000) / 1000 };
}

export function readCaptions(project) {
  const raw = project?.captions;
  if (!raw || typeof raw !== "object") return defaultCaptions();
  const cues = Array.isArray(raw.cues)
    ? raw.cues.filter((c) => c && typeof c.text === "string" && Number.isFinite(c.start) && Number.isFinite(c.end) && c.end > c.start)
    : [];
  return {
    enabled: raw.enabled !== false,
    burn_in: raw.burn_in !== false,
    style: normalizeStyle(raw.style),
    cues,
  };
}

export function ensureCaptions(project) {
  if (!project.captions || typeof project.captions !== "object") {
    project.captions = defaultCaptions();
  } else {
    project.captions.enabled = project.captions.enabled !== false;
    project.captions.burn_in = project.captions.burn_in !== false;
    project.captions.style = normalizeStyle(project.captions.style);
    if (!Array.isArray(project.captions.cues)) project.captions.cues = [];
  }
  return project.captions;
}

export function sortCues(cues) {
  cues.sort((a, b) => a.start - b.start || a.end - b.end || String(a.id).localeCompare(String(b.id)));
  return cues;
}

export function activeCuesAt(captions, frame) {
  if (!captions || !captions.enabled || !Array.isArray(captions.cues) || !captions.cues.length) return [];
  const f = Math.floor(Number(frame) || 0);
  return captions.cues.filter((cue) => cue.start <= f && f < cue.end);
}

export function clipCuesToRange(cues, first, last) {
  const a = Math.max(0, Math.round(Number(first) || 0));
  const b = Math.round(Number(last) || 0);
  if (b <= a || !Array.isArray(cues)) return [];
  const out = [];
  for (const cue of cues) {
    if (cue.end <= a || cue.start >= b) continue;
    const start = Math.max(cue.start, a) - a;
    const end = Math.min(cue.end, b) - a;
    if (end > start) out.push({ ...cue, start, end });
  }
  return sortCues(out);
}

export function clampCueTiming(start, end, minFrames = 1) {
  const s = Math.max(0, Math.round(Number(start) || 0));
  const e = Math.max(s + Math.max(1, minFrames), Math.round(Number(end) || 0));
  return [s, e];
}

export function fontFamilyForPreset(preset, customFontFamily = "") {
  if (customFontFamily) return `"${customFontFamily}", system-ui, sans-serif`;
  if (preset?.font_kind === "serif") return 'Georgia, "Times New Roman", serif';
  if (preset?.font_kind === "mono") return 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
  return 'system-ui, -apple-system, "Segoe UI", Arial, sans-serif';
}

export function overlayStylesFor(style, stageW, stageH, customFontFamily = "") {
  const clean = normalizeStyle(style);
  const preset = CAPTION_PRESETS[clean.preset] || CAPTION_PRESETS.classic;
  const w = Math.max(160, Number(stageW) || 640);
  const h = Math.max(90, Number(stageH) || 360);
  const baseDim = Math.min(w, h);
  const fontPx = Math.max(11, Math.round(baseDim * 0.058 * preset.size_scale * clean.size));
  const marginPx = Math.round(h * clean.margin);
  const padX = Math.round(fontPx * preset.box_pad_x);
  const padY = Math.round(fontPx * preset.box_pad_y);
  const radiusPx = Math.round(fontPx * preset.box_radius);
  const strokePx = preset.stroke_color ? Math.max(1, Math.round(fontPx * preset.stroke_ratio * 10) / 10) : 0;
  const accentPx = preset.accent_color ? Math.max(3, Math.round(fontPx * 0.16)) : 0;
  const shadow = preset.shadow_color
    ? `${Math.round(fontPx * preset.shadow_offset[0])}px ${Math.round(fontPx * preset.shadow_offset[1])}px ${Math.max(1, Math.round(fontPx * 0.08))}px ${preset.shadow_color}`
    : "none";

  return {
    preset,
    container: {
      justifyContent: clean.position === "top" ? "flex-start" : clean.position === "middle" ? "center" : "flex-end",
      paddingTop: clean.position === "top" ? `${marginPx}px` : "4px",
      paddingBottom: clean.position === "bottom" ? `${marginPx}px` : "4px",
    },
    card: {
      fontFamily: fontFamilyForPreset(preset, customFontFamily),
      fontSize: `${fontPx}px`,
      fontWeight: preset.font_kind === "sans_bold" ? "700" : "500",
      lineHeight: String(preset.line_spacing),
      color: preset.text_color,
      textTransform: preset.uppercase ? "uppercase" : "none",
      background: preset.box_color || "transparent",
      borderRadius: preset.box_color ? `${radiusPx}px` : "0",
      padding: preset.box_color
        ? `${padY}px ${padX}px ${padY}px ${padX + accentPx}px`
        : "0",
      borderLeft: preset.accent_color ? `${accentPx}px solid ${preset.accent_color}` : "none",
      textShadow: shadow,
      webkitTextStroke: strokePx > 0 ? `${strokePx}px ${preset.stroke_color}` : "0",
    },
  };
}

// Load a project's custom .ttf/.otf font into document.fonts once per URL so preview matches export.
const loadedFonts = new Map();

export async function loadCaptionFont(fontAsset, viewUrlFn) {
  if (!fontAsset?.file || !fontAsset?.subfolder || typeof FontFace === "undefined" || typeof document === "undefined") {
    return "";
  }
  const url = viewUrlFn(fontAsset.file, fontAsset.subfolder);
  const existing = loadedFonts.get(url);
  if (existing) return existing;
  const family = "h3cap_" + fontAsset.file.replace(/[^a-zA-Z0-9]/g, "_").slice(0, 28);
  const promise = (async () => {
    try {
      const face = new FontFace(family, `url("${url}")`);
      await face.load();
      document.fonts.add(face);
      return family;
    } catch (_) {
      return "";
    }
  })();
  loadedFonts.set(url, promise);
  return promise;
}
