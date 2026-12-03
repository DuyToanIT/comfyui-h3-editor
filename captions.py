"""Timeline captions: data model, SRT import/export, optional local Whisper, and FFmpeg burn-in overlays.

Captions live on the project under ``project["captions"]`` with explicit cue IDs so the editor's
three-way revision merge and undo/redo work naturally. Older projects without a ``captions`` key
stay untouched until captions are added.

Burn-in renders transparent RGBA cue plates with Pillow and feeds them to FFmpeg through a single
``concat`` demuxer input plus the core ``overlay`` filter. That works across standard FFmpeg builds
(including builds compiled without libass or libfreetype), avoids platform-specific filter path
escaping, and loads project-archived ``.ttf`` / ``.otf`` custom fonts directly from disk.
"""

import copy
import importlib.util
import json
import os
import re
import uuid

FPS = 24

FONT_EXTENSIONS = (".ttf", ".otf")
MAX_FONT_BYTES = 20 << 20
MAX_CUES = 2000
MAX_TEXT = 1000

POSITIONS = ("bottom", "middle", "top")
WHISPER_MODELS = ("tiny", "base", "small", "medium", "large-v3")
DEFAULT_WHISPER_MODEL = "base"

# Shared specification for both backend Pillow rendering and frontend viewer preview.
STYLE_PRESETS = {
    "classic": {
        "id": "classic",
        "label": "Classic",
        "description": "Crisp white text with dark outline and subtle shadow.",
        "font_kind": "sans_bold",
        "text_color": "#ffffff",
        "stroke_color": "#111318",
        "stroke_ratio": 0.085,
        "shadow_color": "#000000cc",
        "shadow_offset": [0.0, 0.06],
        "box_color": None,
        "box_radius": 0.0,
        "box_pad_x": 0.0,
        "box_pad_y": 0.0,
        "accent_color": None,
        "uppercase": False,
        "size_scale": 1.0,
        "line_spacing": 1.24,
    },
    "box": {
        "id": "box",
        "label": "Boxed",
        "description": "White text inside a translucent dark pill for busy scenes.",
        "font_kind": "sans_regular",
        "text_color": "#f8fafc",
        "stroke_color": None,
        "stroke_ratio": 0.0,
        "shadow_color": None,
        "shadow_offset": [0.0, 0.0],
        "box_color": "#0b0e14cc",
        "box_radius": 0.28,
        "box_pad_x": 0.48,
        "box_pad_y": 0.26,
        "accent_color": None,
        "uppercase": False,
        "size_scale": 0.96,
        "line_spacing": 1.26,
    },
    "cinema": {
        "id": "cinema",
        "label": "Cinema",
        "description": "Warm ivory lettering with soft shadow in a restrained size.",
        "font_kind": "serif",
        "text_color": "#f7f1de",
        "stroke_color": "#0d0c09b8",
        "stroke_ratio": 0.045,
        "shadow_color": "#000000d9",
        "shadow_offset": [0.0, 0.075],
        "box_color": None,
        "box_radius": 0.0,
        "box_pad_x": 0.0,
        "box_pad_y": 0.0,
        "accent_color": None,
        "uppercase": False,
        "size_scale": 0.92,
        "line_spacing": 1.28,
    },
    "bold": {
        "id": "bold",
        "label": "Bold Social",
        "description": "High-contrast uppercase gold lettering with heavy dark stroke.",
        "font_kind": "sans_bold",
        "text_color": "#ffe44d",
        "stroke_color": "#0a0a0c",
        "stroke_ratio": 0.125,
        "shadow_color": "#000000e6",
        "shadow_offset": [0.04, 0.085],
        "box_color": None,
        "box_radius": 0.0,
        "box_pad_x": 0.0,
        "box_pad_y": 0.0,
        "accent_color": None,
        "uppercase": True,
        "size_scale": 1.12,
        "line_spacing": 1.18,
    },
    "minimal": {
        "id": "minimal",
        "label": "Minimal",
        "description": "Quiet clean sans captions with soft dark backing.",
        "font_kind": "sans_regular",
        "text_color": "#eef2f6",
        "stroke_color": None,
        "stroke_ratio": 0.0,
        "shadow_color": "#000000b3",
        "shadow_offset": [0.0, 0.05],
        "box_color": "#0f141c85",
        "box_radius": 0.2,
        "box_pad_x": 0.36,
        "box_pad_y": 0.18,
        "accent_color": None,
        "uppercase": False,
        "size_scale": 0.86,
        "line_spacing": 1.24,
    },
    "highlight": {
        "id": "highlight",
        "label": "Accent Bar",
        "description": "Dark editorial card with a warm gold left accent stripe.",
        "font_kind": "sans_bold",
        "text_color": "#ffffff",
        "stroke_color": None,
        "stroke_ratio": 0.0,
        "shadow_color": None,
        "shadow_offset": [0.0, 0.0],
        "box_color": "#111621de",
        "box_radius": 0.18,
        "box_pad_x": 0.56,
        "box_pad_y": 0.28,
        "accent_color": "#f5b942",
        "uppercase": False,
        "size_scale": 0.96,
        "line_spacing": 1.25,
    },
    "broadcast": {
        "id": "broadcast",
        "label": "Broadcast",
        "description": "High-legibility closed-caption monospace bar on solid jet black.",
        "font_kind": "mono",
        "text_color": "#f3f5f8",
        "stroke_color": None,
        "stroke_ratio": 0.0,
        "shadow_color": None,
        "shadow_offset": [0.0, 0.0],
        "box_color": "#050608f0",
        "box_radius": 0.08,
        "box_pad_x": 0.46,
        "box_pad_y": 0.24,
        "accent_color": None,
        "uppercase": False,
        "size_scale": 0.92,
        "line_spacing": 1.24,
    },
    "paper": {
        "id": "paper",
        "label": "Editorial Light",
        "description": "Deep ink lettering on a warm light card for dark footage.",
        "font_kind": "sans_bold",
        "text_color": "#12161f",
        "stroke_color": None,
        "stroke_ratio": 0.0,
        "shadow_color": None,
        "shadow_offset": [0.0, 0.0],
        "box_color": "#f4f1eaeb",
        "box_radius": 0.24,
        "box_pad_x": 0.48,
        "box_pad_y": 0.24,
        "accent_color": None,
        "uppercase": False,
        "size_scale": 0.94,
        "line_spacing": 1.24,
    },
    "signal": {
        "id": "signal",
        "label": "Cyber Signal",
        "description": "Uppercase ice-cyan display captions with deep navy outline.",
        "font_kind": "sans_bold",
        "text_color": "#7ef9ff",
        "stroke_color": "#081424",
        "stroke_ratio": 0.105,
        "shadow_color": "#020812e0",
        "shadow_offset": [0.0, 0.07],
        "box_color": None,
        "box_radius": 0.0,
        "box_pad_x": 0.0,
        "box_pad_y": 0.0,
        "accent_color": None,
        "uppercase": True,
        "size_scale": 1.04,
        "line_spacing": 1.2,
    },
    "amber": {
        "id": "amber",
        "label": "Warm Subtitle",
        "description": "Classic soft amber film lettering with thin dark edge.",
        "font_kind": "sans_regular",
        "text_color": "#f3cf7a",
        "stroke_color": "#181108cc",
        "stroke_ratio": 0.06,
        "shadow_color": "#000000d6",
        "shadow_offset": [0.0, 0.065],
        "box_color": None,
        "box_radius": 0.0,
        "box_pad_x": 0.0,
        "box_pad_y": 0.0,
        "accent_color": None,
        "uppercase": False,
        "size_scale": 0.98,
        "line_spacing": 1.25,
    },
    "slate": {
        "id": "slate",
        "label": "Slate Banner",
        "description": "Frosted slate-blue documentary banner with a teal left stripe.",
        "font_kind": "sans_regular",
        "text_color": "#e8eef7",
        "stroke_color": None,
        "stroke_ratio": 0.0,
        "shadow_color": None,
        "shadow_offset": [0.0, 0.0],
        "box_color": "#1c2a3ce0",
        "box_radius": 0.16,
        "box_pad_x": 0.54,
        "box_pad_y": 0.26,
        "accent_color": "#4fd1c5",
        "uppercase": False,
        "size_scale": 0.94,
        "line_spacing": 1.25,
    },
}

DEFAULT_STYLE = {
    "preset": "classic",
    "font": None,
    "size": 1.0,
    "position": "bottom",
    "margin": 0.08,
}

WHISPER_DOWNLOAD_NOTE = "Clicking Transcribe can download stock Whisper weights on the first run if the selected model is not cached locally."

WHISPER_INSTALL_HINT = (
    "Optional local Whisper is not installed. To transcribe captions from cut audio, "
    "install faster-whisper (recommended) or openai-whisper in ComfyUI's Python environment:\n"
    "  pip install faster-whisper\n"
    "or:\n"
    "  pip install openai-whisper\n"
    + WHISPER_DOWNLOAD_NOTE
)


class WhisperUnavailableError(RuntimeError):
    """Raised when the user requests Whisper generation without an optional Whisper backend installed."""


def preset_list():
    """Serializable style presets for the editor UI."""
    return [copy.deepcopy(STYLE_PRESETS[key]) for key in STYLE_PRESETS]


def new_cue_id():
    return "cap_" + uuid.uuid4().hex[:8]


def default_captions():
    return {
        "enabled": True,
        "burn_in": True,
        "style": copy.deepcopy(DEFAULT_STYLE),
        "cues": [],
    }


def _clean_font_asset(value):
    if value is None or value == "":
        return None
    if not isinstance(value, dict) or not isinstance(value.get("file"), str) or not value["file"].strip():
        raise ValueError("caption font must be a project asset with file and subfolder")
    filename = os.path.basename(value["file"].strip())
    ext = os.path.splitext(filename)[1].lower()
    if ext not in FONT_EXTENSIONS:
        raise ValueError("caption font must be a .ttf or .otf file")
    subfolder = str(value.get("subfolder") or "").replace("\\", "/").strip("/")
    if not subfolder:
        raise ValueError("caption font needs its project subfolder")
    asset = {"file": filename, "subfolder": subfolder}
    label = str(value.get("name") or "").strip()
    if label:
        asset["name"] = label[:120]
    return asset


def clean_style(value):
    if value is None:
        return copy.deepcopy(DEFAULT_STYLE)
    if not isinstance(value, dict):
        raise ValueError("caption style must be an object")
    preset = str(value.get("preset") or "classic")
    if preset not in STYLE_PRESETS:
        raise ValueError("caption preset must be one of %s" % ", ".join(STYLE_PRESETS))
    position = str(value.get("position") or "bottom")
    if position not in POSITIONS:
        raise ValueError("caption position must be one of %s" % ", ".join(POSITIONS))
    raw_size = value.get("size", 1.0)
    if isinstance(raw_size, bool) or not isinstance(raw_size, (int, float)):
        raise ValueError("caption size must be a number")
    size = round(max(0.5, min(2.0, float(raw_size))), 2)
    raw_margin = value.get("margin", 0.08)
    if isinstance(raw_margin, bool) or not isinstance(raw_margin, (int, float)):
        raise ValueError("caption margin must be a number")
    margin = round(max(0.02, min(0.25, float(raw_margin))), 3)
    font = _clean_font_asset(value.get("font"))
    return {
        "preset": preset,
        "font": font,
        "size": size,
        "position": position,
        "margin": margin,
    }


def _clean_text(value):
    if not isinstance(value, str):
        raise ValueError("caption text must be a string")
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in normalized.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    text = "\n".join(lines)
    if not text.strip():
        raise ValueError("caption text cannot be empty")
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT].rstrip()
    return text


def clean_cue(cue):
    if not isinstance(cue, dict):
        raise ValueError("each caption cue must be an object")
    cue_id = str(cue.get("id") or "").strip() or new_cue_id()
    start = cue.get("start")
    end = cue.get("end")
    if isinstance(start, bool) or not isinstance(start, (int, float)):
        raise ValueError("caption start must be an integer frame")
    if isinstance(end, bool) or not isinstance(end, (int, float)):
        raise ValueError("caption end must be an integer frame")
    start_f = int(round(start))
    end_f = int(round(end))
    if start_f < 0:
        raise ValueError("caption start frame cannot be negative")
    if end_f <= start_f:
        raise ValueError("caption end frame must be after start frame")
    text = _clean_text(cue.get("text", ""))
    return {"id": cue_id, "start": start_f, "end": end_f, "text": text}


def clean_captions(value):
    """Validate and normalize a project's captions object."""
    if value is None:
        return default_captions()
    if not isinstance(value, dict):
        raise ValueError("captions must be an object")
    enabled = bool(value.get("enabled", True))
    burn_in = bool(value.get("burn_in", True))
    style = clean_style(value.get("style"))
    raw_cues = value.get("cues") or []
    if not isinstance(raw_cues, list):
        raise ValueError("captions cues must be a list")
    if len(raw_cues) > MAX_CUES:
        raise ValueError("a project holds at most %d caption cues" % MAX_CUES)
    seen = set()
    cues = []
    for raw in raw_cues:
        cue = clean_cue(raw)
        if cue["id"] in seen:
            cue["id"] = new_cue_id()
        seen.add(cue["id"])
        cues.append(cue)
    cues.sort(key=lambda c: (c["start"], c["end"], c["id"]))
    return {"enabled": enabled, "burn_in": burn_in, "style": style, "cues": cues}


def project_captions(project):
    """Normalized captions view of a project without mutating older projects."""
    raw = project.get("captions") if isinstance(project, dict) else None
    if not raw:
        return default_captions()
    try:
        return clean_captions(raw)
    except ValueError:
        return default_captions()


def clip_cues(cues, first, last):
    """Clip cues to timeline frame range [first, last) and rebase to [0, last - first)."""
    first = int(first)
    last = int(last)
    if last <= first:
        return []
    out = []
    for raw in cues or []:
        start = int(raw["start"])
        end = int(raw["end"])
        if end <= first or start >= last:
            continue
        clipped_start = max(start, first) - first
        clipped_end = min(end, last) - first
        if clipped_end > clipped_start:
            out.append({
                "id": raw.get("id") or new_cue_id(),
                "start": clipped_start,
                "end": clipped_end,
                "text": raw["text"],
            })
    out.sort(key=lambda c: (c["start"], c["end"], c["id"]))
    return out


def slice_captions(captions_data, first, last):
    """Clip and rebase a project's captions object to frame range [first, last)."""
    cleaned = clean_captions(captions_data)
    cleaned["cues"] = clip_cues(cleaned["cues"], first, last)
    return cleaned


def replace_cues_in_range(existing_cues, new_cues, first, last):
    """Replace only the [first, last) span while preserving cue fragments outside the range."""
    first = int(first)
    last = int(last)
    if last <= first:
        return [clean_cue(c) for c in (existing_cues or [])]
    kept = []
    for raw in existing_cues or []:
        cue = clean_cue(raw)
        start, end = cue["start"], cue["end"]
        if end <= first or start >= last:
            kept.append(cue)
        else:
            if start < first:
                kept.append({"id": cue["id"], "start": start, "end": first, "text": cue["text"]})
            if end > last:
                frag_id = new_cue_id() if start < first else cue["id"]
                kept.append({"id": frag_id, "start": last, "end": end, "text": cue["text"]})
    inserted = []
    for raw in new_cues or []:
        cue = clean_cue(raw)
        s = max(first, cue["start"])
        e = min(last, cue["end"])
        if e > s:
            inserted.append({"id": cue["id"], "start": s, "end": e, "text": cue["text"]})
    combined = kept + inserted
    combined.sort(key=lambda c: (c["start"], c["end"], c["id"]))
    return combined


def transcription_fingerprint(project):
    """Canonical snapshot of cut audio inputs and caption cues to detect stale long-running writes."""
    if not isinstance(project, dict):
        return ""
    clips_by_id = {c.get("id"): c for c in (project.get("clips") or []) if isinstance(c, dict)}
    placed = []
    for item in project.get("timeline") or []:
        if not isinstance(item, dict):
            continue
        clip = clips_by_id.get(item.get("clip")) or {}
        active_id = clip.get("active")
        take = next((t for t in (clip.get("takes") or []) if isinstance(t, dict) and t.get("id") == active_id), None)
        placed.append({
            "id": item.get("id"),
            "clip": item.get("clip"),
            "start": item.get("start"),
            "in": item.get("in"),
            "out": item.get("out"),
            "speed": item.get("speed"),
            "gain": item.get("gain"),
            "fade_in": item.get("fade_in"),
            "fade_out": item.get("fade_out"),
            "gain_points": item.get("gain_points"),
            "transition": item.get("transition"),
            "take": {
                "id": take.get("id"),
                "file": take.get("file"),
                "subfolder": take.get("subfolder"),
                "frames": take.get("frames"),
            } if take else None,
        })
    cap = project_captions(project) if project.get("captions") else None
    payload = {
        "timeline": placed,
        "sounds": project.get("sounds") or [],
        "audio_tracks": project.get("audio_tracks") or {},
        "cues": cap["cues"] if cap else [],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def ensure_captions(project):
    if not isinstance(project.get("captions"), dict):
        project["captions"] = default_captions()
    else:
        project["captions"] = clean_captions(project["captions"])
    return project["captions"]


def add_cue(project, fields):
    cap = ensure_captions(project)
    if len(cap["cues"]) >= MAX_CUES:
        raise ValueError("a project holds at most %d caption cues" % MAX_CUES)
    cue = clean_cue(fields)
    while any(existing["id"] == cue["id"] for existing in cap["cues"]):
        cue["id"] = new_cue_id()
    cap["cues"].append(cue)
    cap["cues"].sort(key=lambda c: (c["start"], c["end"], c["id"]))
    return cue


def update_cue(project, cue_id, fields):
    cap = ensure_captions(project)
    for index, existing in enumerate(cap["cues"]):
        if existing["id"] == cue_id:
            merged = dict(existing, **(fields or {}), id=cue_id)
            cap["cues"][index] = clean_cue(merged)
            cap["cues"].sort(key=lambda c: (c["start"], c["end"], c["id"]))
            return cap["cues"][index]
    raise ValueError("no caption cue named %s" % cue_id)


def remove_cue(project, cue_id):
    cap = ensure_captions(project)
    before = len(cap["cues"])
    cap["cues"] = [c for c in cap["cues"] if c["id"] != cue_id]
    if len(cap["cues"]) == before:
        raise ValueError("no caption cue named %s" % cue_id)


def set_captions(project, fields):
    cap = ensure_captions(project)
    if not isinstance(fields, dict):
        raise ValueError("caption settings must be an object")
    updated = copy.deepcopy(cap)
    if "enabled" in fields:
        updated["enabled"] = bool(fields["enabled"])
    if "burn_in" in fields:
        updated["burn_in"] = bool(fields["burn_in"])
    if "style" in fields and isinstance(fields["style"], dict):
        updated["style"] = clean_style({**updated["style"], **fields["style"]})
    if "cues" in fields:
        updated["cues"] = fields["cues"]
    project["captions"] = clean_captions(updated)
    return project["captions"]


# ---------------------------------------------------------------------------
# SRT import / export
# ---------------------------------------------------------------------------

_SRT_TIME_RE = re.compile(
    r"^\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})(?:\s+.*)?$"
)
_SRT_TAG_RE = re.compile(r"</?(?:i|b|u|s|font(?:\s+[^>]*)?)>", re.IGNORECASE)


def _hmsm_to_seconds(h, m, s, ms):
    ms_str = ms.ljust(3, "0")[:3]
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms_str) / 1000.0


def _seconds_to_srt_time(seconds):
    total_ms = max(0, int(round(float(seconds) * 1000.0)))
    hours, rem = divmod(total_ms, 3600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return "%02d:%02d:%02d,%03d" % (hours, minutes, secs, ms)


def parse_srt(text, fps=FPS, offset_frames=0):
    """Parse SubRip (.srt) text into normalized timeline cue dicts."""
    if not isinstance(text, str):
        raise ValueError("SRT content must be text")
    cleaned = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", cleaned.strip())
    cues = []
    offset = int(offset_frames)
    for block in blocks:
        lines = [line for line in block.split("\n") if line.strip() != ""]
        if not lines:
            continue
        time_idx = None
        match = None
        for idx, line in enumerate(lines[:2]):
            m = _SRT_TIME_RE.match(line)
            if m:
                time_idx = idx
                match = m
                break
        if match is None:
            continue
        start_sec = _hmsm_to_seconds(*match.groups()[:4])
        end_sec = _hmsm_to_seconds(*match.groups()[4:8])
        if end_sec <= start_sec:
            continue
        body_lines = [_SRT_TAG_RE.sub("", line).strip() for line in lines[time_idx + 1:]]
        body = "\n".join(line for line in body_lines if line)
        if not body:
            continue
        start_f = max(0, int(round(start_sec * fps)) + offset)
        end_f = max(start_f + 1, int(round(end_sec * fps)) + offset)
        cues.append(clean_cue({"id": new_cue_id(), "start": start_f, "end": end_f, "text": body}))
        if len(cues) >= MAX_CUES:
            break
    if not cues:
        raise ValueError("no valid SRT cues found; expected HH:MM:SS,mmm --> HH:MM:SS,mmm entries")
    cues.sort(key=lambda c: (c["start"], c["end"], c["id"]))
    return cues


def format_srt(cues, fps=FPS, span=None):
    """Format timeline cues into SubRip (.srt) text. Optional span=(first, last) clips and rebases."""
    rows = clip_cues(cues, span[0], span[1]) if span is not None else [clean_cue(c) for c in (cues or [])]
    rows.sort(key=lambda c: (c["start"], c["end"], c["id"]))
    parts = []
    for index, cue in enumerate(rows, 1):
        start_tc = _seconds_to_srt_time(cue["start"] / float(fps))
        end_tc = _seconds_to_srt_time(cue["end"] / float(fps))
        parts.append("%d\n%s --> %s\n%s" % (index, start_tc, end_tc, cue["text"]))
    return ("\n\n".join(parts) + "\n") if parts else ""


# ---------------------------------------------------------------------------
# Optional local Whisper transcription
# ---------------------------------------------------------------------------


def _has_module(name):
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _detect_device():
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    return "cpu"


def whisper_status():
    """Report whether an optional local Whisper package is available without importing or downloading models."""
    backend = None
    if _has_module("faster_whisper"):
        backend = "faster-whisper"
    elif _has_module("whisper"):
        backend = "openai-whisper"
    return {
        "available": backend is not None,
        "backend": backend,
        "backends_checked": ["faster-whisper", "openai-whisper"],
        "models": list(WHISPER_MODELS),
        "default_model": DEFAULT_WHISPER_MODEL,
        "device": _detect_device() if backend else "cpu",
        "download_note": WHISPER_DOWNLOAD_NOTE,
        "install_hint": "" if backend else WHISPER_INSTALL_HINT,
    }


def _split_text_lines(text, max_chars=42, max_lines=2):
    """Split text into balanced caption chunks fitting max_chars * max_lines."""
    words = text.split()
    if not words:
        return []
    limit = max(12, int(max_chars) * max(1, int(max_lines)))
    chunks = []
    current = []
    length = 0
    for word in words:
        extra = len(word) + (1 if current else 0)
        if current and length + extra > limit:
            chunks.append(" ".join(current))
            current = [word]
            length = len(word)
        else:
            current.append(word)
            length += extra
    if current:
        chunks.append(" ".join(current))
    return chunks


def segments_to_cues(segments, fps=FPS, offset_frames=0, max_chars=42, max_lines=2):
    """Convert raw Whisper segments (with optional word timestamps) into clean timeline frame cues."""
    cues = []
    offset = int(offset_frames)
    limit = max(12, int(max_chars) * max(1, int(max_lines)))
    for seg in segments or []:
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        start_s = float(seg.get("start", 0.0))
        end_s = float(seg.get("end", start_s))
        if end_s <= start_s:
            end_s = start_s + 0.25
        words = seg.get("words") or []
        if words and len(text) > limit:
            group = []
            group_len = 0
            for item in words:
                token = str(item.get("word") or "").strip()
                if not token:
                    continue
                extra = len(token) + (1 if group else 0)
                if group and group_len + extra > limit:
                    g_start = float(group[0].get("start", start_s))
                    g_end = float(group[-1].get("end", g_start + 0.2))
                    cues.append((g_start, max(g_end, g_start + 0.1), " ".join(w["word"] for w in group)))
                    group = [{"word": token, "start": item.get("start", g_end), "end": item.get("end", g_end)}]
                    group_len = len(token)
                else:
                    group.append({"word": token, "start": item.get("start", start_s), "end": item.get("end", end_s)})
                    group_len += extra
            if group:
                g_start = float(group[0].get("start", start_s))
                g_end = float(group[-1].get("end", end_s))
                cues.append((g_start, max(g_end, g_start + 0.1), " ".join(w["word"] for w in group)))
            continue

        chunks = _split_text_lines(text, max_chars=max_chars, max_lines=max_lines)
        if len(chunks) <= 1:
            cues.append((start_s, end_s, text))
        else:
            total_chars = max(1, sum(len(c) for c in chunks))
            cursor = start_s
            duration = end_s - start_s
            for idx, chunk in enumerate(chunks):
                nxt = end_s if idx == len(chunks) - 1 else cursor + duration * (len(chunk) / float(total_chars))
                cues.append((cursor, max(nxt, cursor + 0.1), chunk))
                cursor = nxt

    out = []
    prev_end = 0
    for start_s, end_s, body in cues:
        start_f = max(prev_end, max(0, int(round(start_s * fps)) + offset))
        end_f = max(start_f + 1, int(round(end_s * fps)) + offset)
        out.append(clean_cue({"id": new_cue_id(), "start": start_f, "end": end_f, "text": body}))
        prev_end = end_f
        if len(out) >= MAX_CUES:
            break
    return out


def transcribe_audio(audio_path, model_size=DEFAULT_WHISPER_MODEL, language=None, fps=FPS, offset_frames=0):
    """Transcribe a WAV file using whichever optional local Whisper backend is installed."""
    status = whisper_status()
    if not status["available"]:
        raise WhisperUnavailableError(WHISPER_INSTALL_HINT)
    model_name = str(model_size or DEFAULT_WHISPER_MODEL).strip()
    if model_name not in WHISPER_MODELS:
        raise ValueError("Whisper model must be one of %s" % ", ".join(WHISPER_MODELS))
    lang = str(language or "").strip() or None
    backend = status["backend"]
    raw_segments = []
    detected_language = lang

    if backend == "faster-whisper":
        from faster_whisper import WhisperModel

        device = status["device"]
        compute_type = "float16" if device == "cuda" else "int8"
        model = WhisperModel(model_name, device=device, compute_type=compute_type)
        seg_iter, info = model.transcribe(audio_path, language=lang, word_timestamps=True, vad_filter=True)
        detected_language = getattr(info, "language", lang)
        for seg in seg_iter:
            words = []
            for w in getattr(seg, "words", None) or []:
                words.append({"word": getattr(w, "word", ""), "start": getattr(w, "start", seg.start), "end": getattr(w, "end", seg.end)})
            raw_segments.append({"start": float(seg.start), "end": float(seg.end), "text": str(seg.text or "").strip(), "words": words})
    else:
        import whisper

        model = whisper.load_model(model_name, device=status["device"])
        result = model.transcribe(audio_path, language=lang, word_timestamps=True)
        detected_language = result.get("language") or lang
        for seg in result.get("segments") or []:
            raw_segments.append({
                "start": float(seg.get("start", 0.0)),
                "end": float(seg.get("end", 0.0)),
                "text": str(seg.get("text") or "").strip(),
                "words": seg.get("words") or [],
            })

    cues = segments_to_cues(raw_segments, fps=fps, offset_frames=offset_frames)
    return {"cues": cues, "backend": backend, "model": model_name, "language": detected_language}


# ---------------------------------------------------------------------------
# Cut audio extraction for Whisper
# ---------------------------------------------------------------------------


def build_cut_audio_command(store, project, paths, out_wav, sound_paths=None, span=None):
    """Build an audio-only FFmpeg command rendering the cut's mixed audio as 16 kHz mono WAV."""
    clips = {c["id"]: c for c in project.get("clips", [])}
    items = sorted(
        (i for i in project.get("timeline", []) if i.get("clip") in paths),
        key=lambda i: i["start"],
    )
    sound_paths = sound_paths or {}
    window = store.export_window(project, span) if span is not None else None
    if window:
        first, last = window
        items = [i for i in items if i["start"] < last and store.item_end(i) > first]
        sounds = [s for s in project.get("sounds") or [] if s["start"] < last and s["start"] + s["frames"] > first]
        origin = min([first] + [row["start"] for row in (*items, *sounds)])
        items = [dict(i, start=i["start"] - origin) for i in items]
        project = dict(project, sounds=[dict(s, start=s["start"] - origin) for s in sounds])
        window = first - origin, last - origin

    usable_sounds = [
        row for row in (project.get("sounds") or [])
        if row.get("id") in sound_paths and row.get("gain", 1.0)
    ]
    if not items and not usable_sounds:
        raise ValueError("there is no rendered clip or sound track on the timeline to transcribe")

    fps = store.FPS
    sound_fmt = store.SOUND_FORMAT
    args = ["ffmpeg", "-y", "-v", "error"]
    chains = []
    audio = None
    cursor = 0
    step = 0

    def silence(label, frames):
        seconds = frames / float(fps)
        chains.append("anullsrc=r=48000:cl=stereo:d=%.8f,atrim=end_sample=%d,%s[%sa]" % (
            seconds, frames * 48000 // fps, sound_fmt, label))

    def join_audio(next_audio):
        nonlocal audio, step
        if audio is None:
            audio = next_audio
            return
        chains.append("[%s][%s]concat=n=2:v=0:a=1[ja%s]" % (audio, next_audio, step))
        audio = "ja%s" % step
        step += 1

    for index, item in enumerate(items):
        args += ["-i", paths[item["clip"]]]
        speed = store.clean_speed(item.get("speed"))
        first_f, last_f = int(item["in"]), int(item["out"])
        tempo = store.tempo_chain(speed)
        gain = store.clean_gain(item.get("gain"))
        frames = store.item_length(item)
        samples = frames * 48000 // fps
        take = store.active_take(clips[item["clip"]]) or {}
        source_frames = take.get("frames", last_f)
        envelope = store.sound_envelope_filter({
            **item, "frames": frames, "seconds": source_frames / fps,
            "offset": first_f / fps, "rate": speed,
            **{key: min(item.get("_fade_frames", frames), item.get(key, 0)) for key in ("fade_in", "fade_out")},
            "gain_points": [p for p in item.get("gain_points", []) if p["frame"] <= source_frames],
        })
        chains.append("[%s:a]atrim=start=%.5f:end=%.5f,asetpts=PTS-STARTPTS,%s%s%s%s,apad=whole_len=%d,atrim=end_sample=%d[a%s]" % (
            index, first_f / float(fps), last_f / float(fps), tempo + "," if tempo else "",
            "volume=%.3f," % gain if gain != 1 else "", sound_fmt, envelope, samples, samples, index))
        overlap = cursor - item["start"]
        transition = item.get("transition")
        if transition and overlap > 0 and audio is not None:
            seconds = overlap / float(fps)
            chains.append("[%s][a%s]acrossfade=d=%.5f[xa%s]" % (audio, index, seconds, index))
            audio = "xa%s" % index
        else:
            gap = item["start"] - cursor
            if gap > 0:
                silence("g%s" % index, gap)
                join_audio("g%sa" % index)
            join_audio("a%s" % index)
        cursor = item["start"] + frames

    timeline_end = window[1] if window else max(
        store.scene_end(project),
        max((s.get("start", 0) + s.get("frames", 0) for s in usable_sounds), default=0),
    )
    if timeline_end > cursor:
        silence("tail", timeline_end - cursor)
        join_audio("taila")
        cursor = timeline_end

    picture_track = store.audio_track_filter(project, 0)
    if picture_track and audio is not None:
        chains.append("[%s]%s[track0]" % (audio, picture_track[1:]))
        audio = "track0"

    extra = []
    for row in project.get("sounds") or []:
        if row.get("id") not in sound_paths or row.get("start", 0) >= cursor or not row.get("gain", 1.0):
            continue
        number = len(items) + len(extra)
        args += ["-i", sound_paths[row["id"]]]
        offset = float(row.get("offset") or 0.0)
        delay = row.get("start", 0) * (48000 // fps)
        delay_arg = str(delay // 48) if delay % 48 == 0 else "%dS" % delay
        chains.append("[%s:a]atrim=start=%.8f:end=%.8f,asetpts=PTS-STARTPTS,volume=%.3f,%s%s%s,adelay=%s:all=1[s%s]" % (
            number, offset, offset + row["frames"] / float(fps), float(row.get("gain", 1.0)), sound_fmt,
            store.sound_envelope_filter(row), store.audio_track_filter(project, (row.get("lane") or 0) + 1, row.get("start", 0)),
            delay_arg, number))
        extra.append("s%s" % number)
    if extra:
        chains.append("[%s]asetnsamples=n=1024:p=0[cut_audio]" % audio)
        chains.append("[cut_audio]%samix=inputs=%s:duration=first:dropout_transition=0:normalize=0[mix]" % (
            "".join("[%s]" % label for label in extra), len(extra) + 1))
        audio = "mix"

    if window:
        first_w, last_w = window
        chains.append("[%s]atrim=start_sample=%d:end_sample=%d,asetpts=PTS-STARTPTS[rangea]" % (
            audio, first_w * 48000 // fps, last_w * 48000 // fps))
        audio = "rangea"

    args += ["-filter_complex", ";".join(chains), "-map", "[%s]" % audio,
             "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", out_wav]
    return args


# ---------------------------------------------------------------------------
# Custom font validation & Pillow RGBA caption burn-in rendering
# ---------------------------------------------------------------------------

_SYSTEM_FONT_CANDIDATES = {
    "sans_bold": (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/Library/Fonts/Arial Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
    ),
    "sans_regular": (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/Library/Fonts/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
    ),
    "serif": (
        "/System/Library/Fonts/Supplemental/Georgia.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
        "/Library/Fonts/Georgia.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        "C:/Windows/Fonts/georgia.ttf",
        "C:/Windows/Fonts/times.ttf",
    ),
    "mono": (
        "/System/Library/Fonts/Supplemental/Courier New Bold.ttf",
        "/System/Library/Fonts/Supplemental/Andale Mono.ttf",
        "/System/Library/Fonts/Menlo.ttc",
        "/Library/Fonts/Courier New Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
        "C:/Windows/Fonts/consolab.ttf",
        "C:/Windows/Fonts/courbd.ttf",
    ),
}


def validate_font_file(path):
    """Verify a .ttf/.otf file exists, fits size limits, and loads cleanly in Pillow."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in FONT_EXTENSIONS:
        raise ValueError("use a .ttf or .otf font file")
    size = os.path.getsize(path)
    if size <= 0 or size > MAX_FONT_BYTES:
        raise ValueError("font file must be between 1 byte and 20 MB")
    from PIL import ImageFont

    try:
        ImageFont.truetype(path, 24)
    except Exception as error:
        raise ValueError("that font file could not be loaded: %s" % error) from error


def _parse_hex_rgba(color):
    if not color:
        return None
    s = str(color).strip().lstrip("#")
    if len(s) == 6:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), 255)
    if len(s) == 8:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), int(s[6:8], 16))
    raise ValueError("invalid color %r" % (color,))


def resolve_font(preset_id, font_path=None, size_px=32):
    """Load custom font if available, else cross-platform preset font, else Pillow sized default."""
    from PIL import ImageFont

    size_px = max(10, int(round(size_px)))
    if font_path and os.path.isfile(font_path):
        try:
            return ImageFont.truetype(font_path, size_px)
        except Exception:
            pass
    preset = STYLE_PRESETS.get(preset_id) or STYLE_PRESETS["classic"]
    kind = preset.get("font_kind") or "sans_regular"
    for candidate in _SYSTEM_FONT_CANDIDATES.get(kind, ()) + _SYSTEM_FONT_CANDIDATES["sans_regular"]:
        if os.path.isfile(candidate):
            try:
                return ImageFont.truetype(candidate, size_px)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=size_px)
    except TypeError:
        return ImageFont.load_default()


def _wrap_text(draw, text, font, max_width, stroke_width):
    """Word-wrap text within max_width pixels while honoring explicit newlines."""
    lines = []
    for paragraph in text.split("\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        words = paragraph.split(" ")
        current = ""
        for word in words:
            if not word:
                continue
            candidate = (current + " " + word) if current else word
            bbox = draw.textbbox((0, 0), candidate, font=font, stroke_width=stroke_width)
            if bbox[2] - bbox[0] <= max_width or not current:
                if not current and bbox[2] - bbox[0] > max_width:
                    # Break a single overlong token by character.
                    piece = ""
                    for ch in word:
                        trial = piece + ch
                        tb = draw.textbbox((0, 0), trial, font=font, stroke_width=stroke_width)
                        if piece and tb[2] - tb[0] > max_width:
                            lines.append(piece)
                            piece = ch
                        else:
                            piece = trial
                    current = piece
                else:
                    current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
    return lines or [text.strip()]


def render_cue_image(texts, width, height, style, font_path=None):
    """Render one transparent RGBA caption overlay frame matching the chosen style preset."""
    from PIL import Image, ImageDraw

    width, height = int(width), int(height)
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    if not texts:
        return image
    clean = clean_style(style)
    preset = STYLE_PRESETS[clean["preset"]]
    base_dim = min(width, height)
    font_px = max(14, int(round(base_dim * 0.058 * preset["size_scale"] * clean["size"])))
    font = resolve_font(clean["preset"], font_path=font_path, size_px=font_px)
    stroke_w = int(round(font_px * preset["stroke_ratio"])) if preset["stroke_color"] else 0

    draw = ImageDraw.Draw(image)
    combined = "\n".join(str(t).strip() for t in texts if str(t).strip())
    if preset.get("uppercase"):
        combined = combined.upper()
    if not combined:
        return image

    pad_x = int(round(font_px * preset["box_pad_x"]))
    pad_y = int(round(font_px * preset["box_pad_y"]))
    accent_w = max(4, int(round(font_px * 0.16))) if preset.get("accent_color") else 0
    max_text_w = max(40, int(round(width * 0.88)) - 2 * pad_x - accent_w)
    lines = _wrap_text(draw, combined, font, max_text_w, stroke_w)

    # Measure each line's visual bounding box and compute uniform line advance.
    metrics = []
    line_advance = max(font_px + 2, int(round(font_px * preset["line_spacing"])))
    max_line_w = 0
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font, stroke_width=stroke_w)
        lw = max(1, bbox[2] - bbox[0])
        lh = max(1, bbox[3] - bbox[1])
        metrics.append((line, bbox, lw, lh))
        max_line_w = max(max_line_w, lw)

    block_h = (len(metrics) - 1) * line_advance + metrics[-1][3]
    total_h = block_h + 2 * pad_y
    margin_px = int(round(height * clean["margin"]))

    position = clean["position"]
    if position == "top":
        box_top = margin_px
    elif position == "middle":
        box_top = (height - total_h) // 2
    else:
        box_top = height - margin_px - total_h
    box_top = max(4, min(max(4, height - total_h - 4), box_top))

    box_w = min(width - 8, max_line_w + 2 * pad_x + accent_w)
    box_left = (width - box_w) // 2
    box_right = box_left + box_w
    box_bottom = box_top + total_h

    if preset.get("box_color"):
        box_fill = _parse_hex_rgba(preset["box_color"])
        radius = int(round(font_px * preset["box_radius"]))
        draw.rounded_rectangle([box_left, box_top, box_right, box_bottom], radius=radius, fill=box_fill)
        if preset.get("accent_color"):
            accent_fill = _parse_hex_rgba(preset["accent_color"])
            draw.rounded_rectangle([box_left, box_top, box_left + accent_w, box_bottom], radius=max(2, radius // 2), fill=accent_fill)

    text_fill = _parse_hex_rgba(preset["text_color"])
    stroke_fill = _parse_hex_rgba(preset["stroke_color"]) if stroke_w > 0 else None
    shadow_fill = _parse_hex_rgba(preset["shadow_color"]) if preset.get("shadow_color") else None
    sh_dx = int(round(font_px * preset["shadow_offset"][0]))
    sh_dy = int(round(font_px * preset["shadow_offset"][1]))

    content_left = box_left + pad_x + accent_w
    content_w = max(1, box_w - 2 * pad_x - accent_w)
    cursor_y = box_top + pad_y

    for line, bbox, lw, _lh in metrics:
        tx = content_left + (content_w - lw) // 2 - bbox[0]
        ty = cursor_y - bbox[1]
        if shadow_fill and (sh_dx or sh_dy):
            draw.text((tx + sh_dx, ty + sh_dy), line, font=font, fill=shadow_fill,
                      stroke_width=stroke_w, stroke_fill=shadow_fill if stroke_w else None)
        draw.text((tx, ty), line, font=font, fill=text_fill,
                  stroke_width=stroke_w, stroke_fill=stroke_fill)
        cursor_y += line_advance

    return image


def build_overlay_segments(cues, total_frames):
    """Turn clipped cues into contiguous disjoint (start, end, [texts]) intervals covering [0, total_frames)."""
    total = max(0, int(total_frames))
    if total == 0:
        return []
    clipped = clip_cues(cues, 0, total)
    if not clipped:
        return []
    points = {0, total}
    for cue in clipped:
        points.add(cue["start"])
        points.add(cue["end"])
    ordered_points = sorted(points)
    segments = []
    for a, b in zip(ordered_points, ordered_points[1:]):
        if b <= a:
            continue
        active = [cue["text"] for cue in clipped if cue["start"] <= a and cue["end"] >= b]
        if segments and segments[-1][2] == active:
            segments[-1] = (segments[-1][0], b, active)
        else:
            segments.append((a, b, active))
    return segments


def prepare_export_overlay(captions_data, total_frames, width, height, work_dir, fps=FPS, span=None,
                           font_resolver=None, burn_in=None):
    """Render RGBA caption PNGs and write a relative-path ffconcat manifest inside work_dir.

    Returns the path to ``captions.ffconcat`` when at least one cue is visible in the export window,
    or ``None`` if no captions need to be burned in.
    """
    if not captions_data:
        return None
    cap = clean_captions(captions_data)
    should_burn = (cap["enabled"] and cap["burn_in"]) if burn_in is None else bool(burn_in)
    if not should_burn or not cap["cues"]:
        return None
    if span is not None:
        first, last = int(span[0]), int(span[1])
        cues = clip_cues(cap["cues"], first, last)
        total = max(0, last - first)
    else:
        total = max(0, int(total_frames))
        cues = clip_cues(cap["cues"], 0, total)
    if not cues or total <= 0:
        return None

    segments = build_overlay_segments(cues, total)
    if not any(texts for _, _, texts in segments):
        return None

    os.makedirs(work_dir, exist_ok=True)
    font_path = None
    font_asset = cap["style"].get("font")
    if font_asset and font_resolver:
        try:
            candidate = font_resolver(font_asset.get("subfolder"), font_asset.get("file"))
            if candidate and os.path.isfile(candidate):
                font_path = candidate
        except Exception:
            font_path = None

    from PIL import Image

    blank_name = "blank.png"
    Image.new("RGBA", (int(width), int(height)), (0, 0, 0, 0)).save(os.path.join(work_dir, blank_name))

    rendered = {}
    lines = ["ffconcat version 1.0"]
    last_name = blank_name
    for start_f, end_f, texts in segments:
        frames = end_f - start_f
        if frames <= 0:
            continue
        if not texts:
            name = blank_name
        else:
            key = tuple(texts)
            name = rendered.get(key)
            if name is None:
                name = "cue_%04d.png" % len(rendered)
                img = render_cue_image(texts, width, height, cap["style"], font_path=font_path)
                img.save(os.path.join(work_dir, name))
                rendered[key] = name
        lines.append("file %s" % name)
        lines.append("duration %.8f" % (frames / float(fps)))
        last_name = name
    # Repeat the final file entry so FFmpeg's concat demuxer honors the last duration cleanly.
    lines.append("file %s" % last_name)

    manifest = os.path.join(work_dir, "captions.ffconcat")
    with open(manifest, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return manifest


def append_overlay_filter(args, chains, video_label, ffconcat_path, fps=FPS):
    """Append a single concat-demuxer caption overlay input and filter chain to export_command."""
    input_index = sum(1 for token in args if token == "-i")
    args += ["-f", "concat", "-safe", "0", "-i", ffconcat_path]
    chains.append("[%d:v]fps=%s,format=rgba,settb=1/%s[capv]" % (input_index, fps, fps))
    chains.append("[%s][capv]overlay=0:0:eof_action=pass,format=yuv420p[capout]" % video_label)
    return "capout"
