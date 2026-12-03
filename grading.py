"""Post-render color grading: non-destructive grade settings, .cube LUT validation, and shared FFmpeg filtergraph.

All grading happens post-composition inside the FFmpeg filtergraph, so final full-timeline export,
marked-range export, and explicit rendered previews share the exact same color pipeline while
leaving source takes untouched. Projects without a grade or with a neutral/disabled grade keep the
exact original export filtergraph with zero extra stages.
"""

import hashlib
import json
import math
import os
import re
import uuid

MAX_LUTS = 32
MAX_LUT_BYTES = 25 * 1024 * 1024
MAX_LUT_3D_SIZE = 128
MAX_LUT_1D_SIZE = 65536
PREVIEW_CLIP_MAX_FRAMES = 24 * 30
PREVIEW_CLIP_DEFAULT_FRAMES = 24 * 3
PREVIEW_FILES_KEPT = 12

GRAIN_SIZES = ("fine", "medium", "coarse")
LUT_KINDS = ("3d", "1d")
LUT_ID_RE = re.compile(r"^lut_[A-Za-z0-9_-]{1,40}$")

# Numeric grading controls: key -> (default, min, max)
NUMERIC_CONTROLS = {
    "exposure": (0.0, -2.0, 2.0),
    "contrast": (0.0, -1.0, 1.0),
    "highlights": (0.0, -1.0, 1.0),
    "shadows": (0.0, -1.0, 1.0),
    "gamma": (0.0, -1.0, 1.0),
    "temperature": (0.0, -1.0, 1.0),
    "tint": (0.0, -1.0, 1.0),
    "saturation": (0.0, -1.0, 1.0),
    "vibrance": (0.0, -1.0, 1.0),
    "lut_strength": (1.0, 0.0, 1.0),
    "grain": (0.0, 0.0, 1.0),
    "vignette": (0.0, 0.0, 1.0),
    "sharpen": (0.0, 0.0, 1.0),
}

GRADE_FIELDS = frozenset((*NUMERIC_CONTROLS.keys(), "enabled", "lut_id", "grain_size", "luts"))
LUT_ENTRY_FIELDS = frozenset(("id", "name", "file", "subfolder", "kind", "size", "title"))


def default_grade():
    """A fresh neutral grade dictionary."""
    out = {"enabled": True}
    for key, (default, _, _) in NUMERIC_CONTROLS.items():
        out[key] = default
    out["lut_id"] = None
    out["grain_size"] = "medium"
    out["luts"] = []
    return out


def _clean_number(value, bounds, field):
    lo, hi = bounds
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a number between %g and %g" % (field, lo, hi))
    number = float(value)
    if not math.isfinite(number) or not lo <= number <= hi:
        raise ValueError("%s must be between %g and %g" % (field, lo, hi))
    rounded = round(number, 4)
    return 0.0 if rounded == 0 else rounded


def _clean_lut_entry(entry):
    if not isinstance(entry, dict):
        raise ValueError("each LUT entry must be an object")
    unknown = set(entry) - LUT_ENTRY_FIELDS
    if unknown:
        raise ValueError("unknown LUT field: %s" % ", ".join(sorted(unknown)))
    lut_id = entry.get("id")
    if not isinstance(lut_id, str) or not LUT_ID_RE.match(lut_id):
        raise ValueError("LUT id must start with lut_ and use letters, digits, _ or -")
    name = str(entry.get("name") or "").strip()
    if not name or len(name) > 80:
        raise ValueError("LUT name must be 1 to 80 characters")
    filename = entry.get("file")
    if (not isinstance(filename, str) or not filename.strip()
            or os.path.basename(filename) != filename
            or "/" in filename or "\\" in filename or ".." in filename
            or not filename.lower().endswith(".cube")):
        raise ValueError("LUT file must be a .cube filename")
    subfolder = entry.get("subfolder")
    if (not isinstance(subfolder, str) or not subfolder.strip()
            or ".." in subfolder.replace("\\", "/").split("/")):
        raise ValueError("LUT subfolder must be a valid project path")
    kind = str(entry.get("kind") or "3d").lower()
    if kind not in LUT_KINDS:
        raise ValueError("LUT kind must be 3d or 1d")
    size = entry.get("size")
    max_size = MAX_LUT_3D_SIZE if kind == "3d" else MAX_LUT_1D_SIZE
    if type(size) is not int or not 2 <= size <= max_size:
        raise ValueError("LUT size must be an integer between 2 and %d" % max_size)
    cleaned = {
        "id": lut_id,
        "name": name,
        "file": filename,
        "subfolder": subfolder.replace("\\", "/").strip("/"),
        "kind": kind,
        "size": size,
    }
    title = entry.get("title")
    if title is not None:
        title_text = str(title).strip()[:120]
        if title_text:
            cleaned["title"] = title_text
    return cleaned


def clean_grade(value, *, strict_lut=True):
    """Validate and normalize a project's post-render grade settings.

    Returns None when value is None or when all settings are neutral defaults with no uploaded LUTs,
    keeping untouched/old projects clean.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("grade must be an object or null")
    unknown = set(value) - GRADE_FIELDS
    if unknown:
        raise ValueError("unknown grade field: %s" % ", ".join(sorted(unknown)))

    out = default_grade()
    if "enabled" in value:
        if not isinstance(value["enabled"], bool):
            raise ValueError("grade enabled must be true or false")
        out["enabled"] = value["enabled"]
    for key, (default, lo, hi) in NUMERIC_CONTROLS.items():
        if key in value and value[key] is not None:
            out[key] = _clean_number(value[key], (lo, hi), key)
        else:
            out[key] = default
    if "grain_size" in value and value["grain_size"] is not None:
        size = str(value["grain_size"]).strip().lower()
        if size not in GRAIN_SIZES:
            raise ValueError("grain_size must be one of %s" % ", ".join(GRAIN_SIZES))
        out["grain_size"] = size

    luts = value.get("luts")
    if luts is not None:
        if not isinstance(luts, list) or len(luts) > MAX_LUTS:
            raise ValueError("luts must be a list of up to %d entries" % MAX_LUTS)
        cleaned_luts = []
        seen = set()
        for entry in luts:
            item = _clean_lut_entry(entry)
            if item["id"] in seen:
                raise ValueError("duplicate LUT id: %s" % item["id"])
            seen.add(item["id"])
            cleaned_luts.append(item)
        out["luts"] = cleaned_luts

    lut_id = value.get("lut_id")
    if lut_id is not None:
        if not isinstance(lut_id, str) or not lut_id.strip():
            raise ValueError("lut_id must be a LUT id or null")
        lut_id = lut_id.strip()
        if any(item["id"] == lut_id for item in out["luts"]):
            out["lut_id"] = lut_id
        elif strict_lut:
            raise ValueError("unknown LUT id: %s" % lut_id)
        else:
            out["lut_id"] = None

    if not out["luts"] and out == default_grade():
        return None
    return out


def active_lut(grade):
    """Return the active LUT metadata entry if one is selected and present in luts, else None."""
    if not isinstance(grade, dict):
        return None
    lut_id = grade.get("lut_id")
    if not lut_id:
        return None
    for item in grade.get("luts") or ():
        if isinstance(item, dict) and item.get("id") == lut_id:
            return item
    return None


def is_neutral(grade):
    """Whether every grading adjustment is at neutral and no LUT would be applied."""
    if not isinstance(grade, dict):
        return True
    for key, (default, _, _) in NUMERIC_CONTROLS.items():
        if key == "lut_strength":
            continue
        if abs(float(grade.get(key, default) or 0.0) - default) > 1e-6:
            return False
    lut = active_lut(grade)
    if lut is not None and float(grade.get("lut_strength", 1.0)) > 1e-6:
        return False
    return True


def is_active(grade):
    """Whether grading should modify video pixels during export or preview."""
    if not isinstance(grade, dict):
        return False
    if not grade.get("enabled", True):
        return False
    return not is_neutral(grade)


def grade_summary(grade):
    """Short human-readable summary of active grading stages for export notes and UI."""
    if not is_active(grade):
        return ""
    parts = []
    tone_keys = ("exposure", "contrast", "highlights", "shadows", "gamma")
    color_keys = ("temperature", "tint", "saturation", "vibrance")
    if any(abs(float(grade.get(k, 0.0) or 0.0)) > 1e-6 for k in (*tone_keys, *color_keys)):
        parts.append("color adjustments")
    lut = active_lut(grade)
    if lut is not None and float(grade.get("lut_strength", 1.0)) > 1e-6:
        strength = int(round(float(grade.get("lut_strength", 1.0)) * 100))
        parts.append("LUT %s (%d%%)" % (lut.get("name") or lut.get("file"), strength))
    if float(grade.get("grain", 0.0) or 0.0) > 1e-6:
        parts.append("film grain")
    if float(grade.get("vignette", 0.0) or 0.0) > 1e-6:
        parts.append("vignette")
    if float(grade.get("sharpen", 0.0) or 0.0) > 1e-6:
        parts.append("sharpen")
    return ", ".join(parts)


def parse_cube_lut(raw_bytes):
    """Validate Adobe .cube LUT bytes (3D or 1D) and return parsed metadata.

    Raises ValueError with a clear message on invalid format, bad size, wrong triplet count,
    binary content, or non-finite values.
    """
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ValueError("LUT upload must be binary file bytes")
    if not raw_bytes:
        raise ValueError("the .cube file is empty")
    if len(raw_bytes) > MAX_LUT_BYTES:
        raise ValueError("the .cube file is larger than %d MB" % (MAX_LUT_BYTES // (1024 * 1024)))
    if b"\x00" in raw_bytes:
        raise ValueError("the .cube file contains binary data and is not a valid text LUT")
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("the .cube file must be UTF-8 or ASCII text") from error

    kind = None
    size = None
    title = ""
    domain_min = [0.0, 0.0, 0.0]
    domain_max = [1.0, 1.0, 1.0]
    entries = 0

    for lineno, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        upper = line.upper()
        if upper.startswith("TITLE"):
            rest = line[5:].strip()
            if rest.startswith('"') and rest.endswith('"') and len(rest) >= 2:
                rest = rest[1:-1]
            title = rest.strip()[:120]
            continue
        if upper.startswith("LUT_3D_SIZE"):
            if kind is not None:
                raise ValueError("line %d: LUT size declared more than once" % lineno)
            parts = line.split()
            if len(parts) != 2 or not parts[1].isdigit():
                raise ValueError("line %d: invalid LUT_3D_SIZE" % lineno)
            val = int(parts[1])
            if not 2 <= val <= MAX_LUT_3D_SIZE:
                raise ValueError("line %d: LUT_3D_SIZE must be between 2 and %d" % (lineno, MAX_LUT_3D_SIZE))
            kind, size = "3d", val
            continue
        if upper.startswith("LUT_1D_SIZE"):
            if kind is not None:
                raise ValueError("line %d: LUT size declared more than once" % lineno)
            parts = line.split()
            if len(parts) != 2 or not parts[1].isdigit():
                raise ValueError("line %d: invalid LUT_1D_SIZE" % lineno)
            val = int(parts[1])
            if not 2 <= val <= MAX_LUT_1D_SIZE:
                raise ValueError("line %d: LUT_1D_SIZE must be between 2 and %d" % (lineno, MAX_LUT_1D_SIZE))
            kind, size = "1d", val
            continue
        if upper.startswith("DOMAIN_MIN") or upper.startswith("DOMAIN_MAX"):
            parts = line.split()
            if len(parts) != 4:
                raise ValueError("line %d: %s needs three numbers" % (lineno, parts[0]))
            try:
                vals = [float(p) for p in parts[1:4]]
            except ValueError as error:
                raise ValueError("line %d: %s values must be numbers" % (lineno, parts[0])) from error
            if any(not math.isfinite(v) for v in vals):
                raise ValueError("line %d: %s values must be finite" % (lineno, parts[0]))
            if upper.startswith("DOMAIN_MIN"):
                domain_min = vals
            else:
                domain_max = vals
            continue
        if upper.startswith("LUT_1D_INPUT_RANGE") or upper.startswith("LUT_3D_INPUT_RANGE"):
            parts = line.split()
            if len(parts) != 3:
                raise ValueError("line %d: %s needs two numbers" % (lineno, parts[0]))
            try:
                lo, hi = float(parts[1]), float(parts[2])
            except ValueError as error:
                raise ValueError("line %d: %s values must be numbers" % (lineno, parts[0])) from error
            if not (math.isfinite(lo) and math.isfinite(hi) and lo < hi):
                raise ValueError("line %d: %s must have min < max" % (lineno, parts[0]))
            continue

        # Data triplet line: R G B
        parts = line.split()
        if len(parts) != 3:
            raise ValueError("line %d: expected three RGB numbers, got %r" % (lineno, line[:40]))
        try:
            rgb = (float(parts[0]), float(parts[1]), float(parts[2]))
        except ValueError as error:
            raise ValueError("line %d: invalid RGB triplet %r" % (lineno, line[:40])) from error
        if any(not math.isfinite(v) for v in rgb):
            raise ValueError("line %d: LUT values must be finite numbers" % lineno)
        entries += 1

    if kind is None or size is None:
        raise ValueError("the .cube file is missing LUT_3D_SIZE or LUT_1D_SIZE")
    if any(lo >= hi for lo, hi in zip(domain_min, domain_max)):
        raise ValueError("DOMAIN_MIN must be smaller than DOMAIN_MAX on every channel")
    expected = size ** 3 if kind == "3d" else size
    if entries != expected:
        raise ValueError("expected %d RGB entries for %s LUT of size %d, found %d" % (expected, kind.upper(), size, entries))

    return {
        "kind": kind,
        "size": size,
        "title": title,
        "domain_min": domain_min,
        "domain_max": domain_max,
        "entries": entries,
    }


def clean_lut_name(filename, parsed_title=""):
    """Clean human-readable display name for an uploaded .cube LUT."""
    base = os.path.splitext(os.path.basename(str(filename or "")))[0].strip()
    candidate = base or str(parsed_title or "").strip() or "LUT"
    cleaned = re.sub(r"[\x00-\x1f]+", " ", candidate).strip()
    return (cleaned or "LUT")[:80]


def make_lut_entry(root_name, folder, filename, parsed):
    """Create a fresh LUT metadata entry stored under <root>/<folder>/luts/."""
    lut_id = "lut_" + uuid.uuid4().hex[:8]
    entry = {
        "id": lut_id,
        "name": clean_lut_name(filename, parsed.get("title") or ""),
        "file": lut_id + ".cube",
        "subfolder": "%s/%s/luts" % (root_name, folder),
        "kind": parsed["kind"],
        "size": int(parsed["size"]),
    }
    if parsed.get("title"):
        entry["title"] = parsed["title"]
    return entry


def resolve_lut_path(grade, resolve_output):
    """Resolve the active LUT file on disk via resolve_output(subfolder, filename).

    Returns None when grading is inactive or no LUT is active with strength > 0.
    Raises ValueError if an active LUT cannot be resolved or is missing on disk.
    """
    if not is_active(grade):
        return None
    lut = active_lut(grade)
    if lut is None or float(grade.get("lut_strength", 1.0)) <= 1e-6:
        return None
    try:
        found = resolve_output(lut.get("subfolder"), lut["file"])
    except Exception as error:
        raise ValueError("the active LUT file could not be resolved") from error
    if not found or not os.path.isfile(found) or not found.lower().endswith(".cube"):
        raise ValueError("the active LUT file %s is missing; upload it again or clear the LUT" % lut.get("name", lut["file"]))
    return found


def escape_filter_path(path):
    """Escape a filesystem path for use as an FFmpeg filtergraph option value (e.g., lut3d=file=...)."""
    text = str(path).replace("\\", "/")
    for ch in ("\\", ":", "'", ",", ";", "[", "]", "=", " "):
        text = text.replace(ch, "\\" + ch)
    return text


def _clamp(value, lo, hi):
    return max(lo, min(hi, value))


def _colorbalance_params(grade):
    temp = float(grade.get("temperature", 0.0) or 0.0)
    tint = float(grade.get("tint", 0.0) or 0.0)
    shadows = float(grade.get("shadows", 0.0) or 0.0)
    highlights = float(grade.get("highlights", 0.0) or 0.0)
    if not any(abs(v) > 1e-6 for v in (temp, tint, shadows, highlights)):
        return None
    rs = _clamp(shadows * 0.30 + temp * 0.08 + tint * 0.05, -1.0, 1.0)
    gs = _clamp(shadows * 0.30 - tint * 0.08, -1.0, 1.0)
    bs = _clamp(shadows * 0.30 - temp * 0.08 + tint * 0.05, -1.0, 1.0)
    rm = _clamp(temp * 0.25 + tint * 0.10, -1.0, 1.0)
    gm = _clamp(-tint * 0.22, -1.0, 1.0)
    bm = _clamp(-temp * 0.25 + tint * 0.10, -1.0, 1.0)
    rh = _clamp(highlights * 0.30 + temp * 0.18 + tint * 0.06, -1.0, 1.0)
    gh = _clamp(highlights * 0.30 - tint * 0.14, -1.0, 1.0)
    bh = _clamp(highlights * 0.30 - temp * 0.18 + tint * 0.06, -1.0, 1.0)
    return (
        "colorbalance=rs=%.4f:gs=%.4f:bs=%.4f:rm=%.4f:gm=%.4f:bm=%.4f:rh=%.4f:gh=%.4f:bh=%.4f"
        % (rs, gs, bs, rm, gm, bm, rh, gh, bh)
    )


def _grain_filter(grade):
    amount = float(grade.get("grain", 0.0) or 0.0)
    if amount <= 1e-6:
        return None
    size = str(grade.get("grain_size") or "medium").lower()
    if size == "fine":
        luma_max, chroma_max, flags = 14, 4, "t+u"
    elif size == "coarse":
        luma_max, chroma_max, flags = 38, 12, "t+u+a"
    else:
        luma_max, chroma_max, flags = 24, 8, "t+u"
    c0s = max(1, int(round(amount * luma_max)))
    c1s = int(round(amount * chroma_max))
    if c1s > 0:
        return "noise=c0s=%d:c0f=%s:c1s=%d:c1f=t+u:c2s=%d:c2f=t+u" % (c0s, flags, c1s, c1s)
    return "noise=c0s=%d:c0f=%s" % (c0s, flags)


def append_export_filter(chains, video_label, grade, lut_path=None, out_label="gradedv", fps=24):
    """Append the post-render grading filtergraph onto chains and return the output video pad label.

    This single builder drives full timeline export, marked-range export, and rendered previews so
    all three paths apply identical color processing. When grade is absent, disabled, or neutral,
    chains is untouched and video_label is returned unchanged.
    """
    if not is_active(grade):
        return video_label

    # Validate normalized bounds defensively in case callers pass an uncleaned dict.
    cleaned = clean_grade(grade, strict_lut=False)
    if not is_active(cleaned):
        return video_label

    pre_filters = []
    exposure = cleaned["exposure"]
    if abs(exposure) > 1e-6:
        pre_filters.append("exposure=exposure=%.4f" % exposure)

    cb = _colorbalance_params(cleaned)
    if cb:
        pre_filters.append(cb)

    contrast = cleaned["contrast"]
    gamma = cleaned["gamma"]
    saturation = cleaned["saturation"]
    if any(abs(v) > 1e-6 for v in (contrast, gamma, saturation)):
        eq_contrast = _clamp(1.0 + contrast * 0.6, 0.2, 2.0)
        eq_gamma = _clamp(2.0 ** (gamma * 0.6), 0.2, 5.0)
        eq_sat = _clamp(1.0 + saturation, 0.0, 2.5)
        pre_filters.append("eq=contrast=%.4f:gamma=%.4f:saturation=%.4f" % (eq_contrast, eq_gamma, eq_sat))

    vibrance = cleaned["vibrance"]
    if abs(vibrance) > 1e-6:
        pre_filters.append("vibrance=intensity=%.4f" % vibrance)

    lut = active_lut(cleaned)
    lut_strength = cleaned["lut_strength"]
    use_lut = lut is not None and lut_strength > 1e-6
    if use_lut:
        if not lut_path or not os.path.isfile(lut_path):
            raise ValueError("the active LUT file is missing; upload it again or clear the LUT")
        escaped = escape_filter_path(lut_path)
        if lut.get("kind") == "1d":
            lut_filter = "lut1d=file=%s:interp=linear" % escaped
        else:
            lut_filter = "lut3d=file=%s:interp=tetrahedral" % escaped

    post_filters = []
    sharpen = cleaned["sharpen"]
    if sharpen > 1e-6:
        post_filters.append("unsharp=5:5:%.4f:5:5:0.0" % (sharpen * 1.5))

    vignette = cleaned["vignette"]
    if vignette > 1e-6:
        post_filters.append("vignette=angle=%.4f:mode=forward:dither=1" % (vignette * 0.95))

    grain = _grain_filter(cleaned)
    if grain:
        post_filters.append("format=yuv420p")
        post_filters.append(grain)

    post_filters.append("format=yuv420p")
    post_filters.append("settb=1/%d" % int(fps))

    if use_lut and lut_strength < 0.999:
        # Partial-strength LUT blend in RGB before post-LUT optics & film grain.
        stage_in = pre_filters + ["format=rgb24", "split[grade_dry][grade_wet_in]"]
        chains.append("[%s]%s" % (video_label, ",".join(stage_in)))
        chains.append("[grade_wet_in]%s[grade_wet]" % lut_filter)
        dry_w = 1.0 - lut_strength
        wet_w = lut_strength
        mix_stage = ["mix=inputs=2:weights='%.4f %.4f':duration=first" % (dry_w, wet_w)] + post_filters
        chains.append("[grade_dry][grade_wet]%s[%s]" % (",".join(mix_stage), out_label))
    else:
        linear = list(pre_filters)
        if use_lut:
            linear.append("format=rgb24")
            linear.append(lut_filter)
        linear.extend(post_filters)
        chains.append("[%s]%s[%s]" % (video_label, ",".join(linear), out_label))

    return out_label


def preview_cache_key(payload):
    """Short deterministic hash for preview filenames."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def export_frame_command(export_args, out_png):
    """Convert an export_command() argument list spanning 1 frame into a lossless PNG frame render.

    Reuses the exact composed + graded filter_complex graph from export_command(), mapping the
    final video stream to out_png and sinking the audio stream to null so FFmpeg stays happy.
    """
    args = list(export_args)
    try:
        fc_index = args.index("-filter_complex")
    except ValueError as error:
        raise ValueError("export command has no filtergraph") from error
    prefix = args[:fc_index + 2]
    maps = [args[i + 1] for i, token in enumerate(args) if token == "-map" and i + 1 < len(args)]
    if not maps:
        raise ValueError("export command has no mapped streams")
    video_map = maps[0]
    audio_map = maps[1] if len(maps) > 1 else None
    cmd = prefix + ["-map", video_map, "-frames:v", "1", out_png]
    if audio_map:
        cmd += ["-map", audio_map, "-f", "null", "-"]
    return cmd


def clip_frame_preview_command(take_path, frame_index, out_png, grade=None, lut_path=None, max_width=960, fps=24):
    """Render a single frame from an unplaced/source clip through the exact same grading filtergraph."""
    frame_index = max(0, int(frame_index))
    chains = [
        "[0:v]trim=start_frame=%d:end_frame=%d,setpts=PTS-STARTPTS,"
        "scale='min(%d,iw)':-2:flags=lanczos,format=yuv420p,settb=1/%d[srcv]"
        % (frame_index, frame_index + 1, int(max_width), int(fps))
    ]
    video = append_export_filter(chains, "srcv", grade, lut_path=lut_path, out_label="gradedv", fps=fps)
    return [
        "ffmpeg", "-y", "-v", "error", "-i", take_path,
        "-filter_complex", ";".join(chains),
        "-map", "[%s]" % video, "-frames:v", "1", out_png,
    ]


def prune_previews(preview_dir, keep=PREVIEW_FILES_KEPT):
    """Keep only the newest rendered grade_* preview files so preview/ does not grow unbounded."""
    try:
        entries = [
            os.path.join(preview_dir, name)
            for name in os.listdir(preview_dir)
            if name.startswith("grade_") and os.path.isfile(os.path.join(preview_dir, name))
        ]
    except OSError:
        return
    if len(entries) <= keep:
        return
    entries.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    for stale in entries[keep:]:
        try:
            os.remove(stale)
        except OSError:
            pass
