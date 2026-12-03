"""Same-host render-worker media staging, collection, and cleanup.

Isolates each worker job under ``<worker_root>/h3take_worker/<token>`` so a
separate ComfyUI instance can run planned H3 draft/final and Seed Hunt graphs
without touching the local output tree. No ComfyUI imports.
"""

from __future__ import annotations

import copy
import errno
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Any

try:
    from . import holds, policy
except ImportError:
    import holds
    import policy

PROJECTS_ROOT = "h3take_projects"
WORKER_ROOT = "h3take_worker"

_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
_PROJECT_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DEVICES = frozenset({"con", "prn", "aux", "nul", "conin$", "conout$"} | {f"{p}{n}" for p in ("com", "lpt") for n in range(10)})
_UNSAFE = frozenset(':<>"|?*')

_READ_BUCKETS = {
    "H3LoadStill": ("assets", "clips", "props"),
    "H3LoadSound": ("assets", "clips"),
    "H3LoadClip": ("clips", "assets"),
    "H3LoadTake": ("clips",),
}
_MAPPED = {"SaveVideo": "SaveVideo"}
for _n in (*_READ_BUCKETS, "H3SaveHold", "H3LivePreview"):
    _MAPPED[_n] = _MAPPED[policy.editor_id(_n)] = _n

_BLOCKED_H3 = ("H3GatedSDPose", "H3IsolateCharacter", "H3TrackSubjectMask", "H3SpriteSheet", "H3VOSR2Video")
_BLOCKED_NODES = frozenset({
    *_BLOCKED_H3, *(policy.editor_id(n) for n in _BLOCKED_H3),
    "LoadImage", "LoadImageMask", "LoadVideo", "LoadAudio", "LoadLatent",
    "VHS_LoadVideo", "VHS_LoadAudio", "VHS_VideoCombine", "VHS_LoadImages",
})
_BLOCKED_PREFIXES = ("Save", "Preview", "H3Save", "H3EditorSave", "H3Load", "H3EditorLoad")
_FILE_KEYS = frozenset({"file", "filepath", "filename", "folder", "directory", "dir", "path", "subfolder"})
_FILE_SUFFIXES = ("_file", "_path", "_dir", "_folder", "_prefix")
_MEDIA_KEYS = frozenset({"image", "images", "video", "videos", "audio", "audios", "mask", "latent"})


class UnsupportedGraph(ValueError):
    """Graph cannot be safely staged for the render worker and should run locally."""


def _is_link(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _token(value: Any) -> str:
    if not isinstance(value, str) or not _TOKEN_RE.fullmatch(value):
        raise ValueError("worker token must be a 32-character lowercase uuid hex")
    return value


def _root_dir(value: Any, label: str) -> Path:
    if not isinstance(value, (str, os.PathLike)) or not (raw := os.fspath(value)) or not isinstance(raw, str):
        raise ValueError(f"{label} must be a non-empty path")
    check = raw.rstrip("/\\") or raw
    if len(check) == 2 and check[1] == ":":
        check = raw
    try:
        st = os.lstat(check)
    except FileNotFoundError as exc:
        raise ValueError(f"{label} does not exist") from exc
    if _is_link(st) or not stat.S_ISDIR(st.st_mode):
        raise ValueError(f"{label} must be a real directory")
    return Path(os.path.realpath(check))


def _roots(local_root: Any, worker_root: Any) -> tuple[Path, Path]:
    local, worker = _root_dir(local_root, "local_root"), _root_dir(worker_root, "worker_root")
    lp, ws = local / PROJECTS_ROOT, worker / WORKER_ROOT
    if local == worker or any(a == b or b in a.parents for a, b in ((worker, lp), (local, ws), (ws, lp), (lp, ws))):
        raise ValueError("local_root and worker_root must be distinct non-overlapping output roots")
    return local, worker


def _segment(part: Any, exc=ValueError) -> str:
    if (not isinstance(part, str) or not part or part in (".", "..") or part.startswith(".") or part != part.strip()
            or part.endswith(".") or any(c in _UNSAFE or c in ("/", "\\") or ord(c) < 32 for c in part)
            or part.rstrip(". ").split(".")[0].strip().lower() in _DEVICES):
        raise exc(f"unsafe path segment: {part!r}")
    return part


def _project_and_take(project: Any, take: Any = None, exc=ValueError) -> tuple[str, str]:
    _segment(project, exc)
    if not _PROJECT_RE.fullmatch(project) or project.lower() == "_cast":
        raise exc(f"invalid project folder name: {project!r}")
    if take is None:
        return project, ""
    _segment(take, exc)
    if os.path.splitext(take)[1] or take.endswith("_") or holds.hold_path(f"{take}_00001_.mp4") != f"{take}{holds.HOLD_SUFFIX}":
        raise exc(f"non-canonical take stem: {take!r}")
    return project, take


def _rel_parts(value: Any, exc=ValueError) -> tuple[str, ...]:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise exc(f"invalid relative path: {value!r}")
    norm = value.replace("\\", "/")
    if norm.startswith("/") or norm.endswith("/"):
        raise exc(f"path must be relative: {value!r}")
    return tuple(_segment(p, exc) for p in norm.split("/"))


def _project_file(value: Any, buckets: tuple[str, ...]) -> tuple[str, str, str]:
    parts = _rel_parts(value, UnsupportedGraph)
    if len(parts) != 4 or parts[0] != PROJECTS_ROOT:
        raise UnsupportedGraph(f"path must be under {PROJECTS_ROOT}/<project>/<dir>/<file>: {value!r}")
    project, _ = _project_and_take(parts[1], exc=UnsupportedGraph)
    if parts[2] not in buckets or parts[3].endswith(".tmp"):
        raise UnsupportedGraph(f"unsupported project path: {value!r}")
    return project, parts[2], parts[3]


def _safe_path(root: Path, parts: tuple[str, ...], *, exist: bool = True, is_dir: bool = False, mkdir: bool = False, exc=ValueError) -> Path:
    """Walk parts under root with lstat at every hop, refusing symlinks and root escapes."""
    cur = root
    for i, part in enumerate(parts):
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            if mkdir:
                try:
                    os.mkdir(cur)
                except FileExistsError:
                    pass
                st = os.lstat(cur)
            elif exist:
                raise
            else:
                cur = root.joinpath(*parts)
                break
        if _is_link(st):
            raise exc(f"symlink not allowed: {'/'.join(parts[:i + 1])}")
        if i == len(parts) - 1 and not is_dir:
            if not stat.S_ISREG(st.st_mode):
                raise exc(f"expected regular file: {'/'.join(parts)}")
        elif not stat.S_ISDIR(st.st_mode):
            raise exc(f"expected directory: {'/'.join(parts[:i + 1])}")
    expected = root.joinpath(*parts)
    if Path(os.path.realpath(cur)) != expected:
        raise exc(f"path escapes root: {'/'.join(parts)}")
    return expected


def _copy_atomic(src: Path, dst: Path, *, link_exc=ValueError) -> None:
    try:
        fd = os.open(src, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError as exc:
        if exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", -1)):
            raise link_exc(f"refusing to read symlink: {src.name}") from exc
        raise
    tmp: str | None = None
    try:
        st = os.fstat(fd)
        if _is_link(st) or not stat.S_ISREG(st.st_mode):
            raise link_exc(f"source is not a regular file: {src.name}")
        with os.fdopen(fd, "rb") as reader:
            fd = -1
            with tempfile.NamedTemporaryFile(mode="wb", dir=dst.parent, prefix=".h3worker_", suffix=".tmp", delete=False) as out:
                tmp = out.name
                shutil.copyfileobj(reader, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
        try:
            dst_st = os.lstat(dst)
        except FileNotFoundError:
            pass
        else:
            if _is_link(dst_st) or not stat.S_ISREG(dst_st.st_mode):
                raise link_exc(f"destination is not a regular file: {dst.name}")
        os.replace(tmp, dst)
        tmp = None
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _check_inputs(node_id: str, cls: str, inputs: dict[str, Any], allowed_key: str | None) -> None:
    if allowed_key is None and (cls in _BLOCKED_NODES or cls.startswith(_BLOCKED_PREFIXES)):
        raise UnsupportedGraph(f"unsupported file-bearing node {node_id} ({cls})")
    is_take = cls in ("H3Take", policy.editor_id("H3Take"))
    for key, val in inputs.items():
        if not isinstance(key, str):
            raise UnsupportedGraph(f"non-string input key on node {node_id}")
        if key == allowed_key:
            continue
        low = key.lower()
        if low in _FILE_KEYS or low.endswith(_FILE_SUFFIXES):
            raise UnsupportedGraph(f"unmapped file input {key!r} on node {node_id} ({cls})")
        if allowed_key is None and low in _MEDIA_KEYS and isinstance(val, str) and val.strip():
            raise UnsupportedGraph(f"string media input {key!r} on node {node_id} ({cls})")
        if isinstance(val, str) and not (is_take and low in ("prompt", "style_markers")):
            norm = val.replace("\\", "/")
            if norm in (PROJECTS_ROOT, WORKER_ROOT) or f"{PROJECTS_ROOT}/" in norm or f"{WORKER_ROOT}/" in norm:
                raise UnsupportedGraph(f"unmapped path reference in {key!r} on node {node_id} ({cls})")


def stage_graph(
    graph: dict[str, Any],
    local_root: str | os.PathLike[str],
    worker_root: str | os.PathLike[str],
    token: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate a planned H3 graph, stage project inputs under h3take_worker/<token>, and rewrite paths."""
    tok = _token(token)
    local, worker = _roots(local_root, worker_root)
    if not isinstance(graph, dict) or not graph:
        raise UnsupportedGraph("graph must be a non-empty dictionary")

    saves, hold_nodes, previews, reads = [], [], [], []
    for nid, node in graph.items():
        if not isinstance(nid, str) or not nid or not isinstance(node, dict):
            raise UnsupportedGraph("malformed graph node")
        cls, inputs = node.get("class_type"), node.get("inputs")
        if not isinstance(cls, str) or not cls or not isinstance(inputs, dict):
            raise UnsupportedGraph(f"node {nid} missing class_type or inputs")
        canon = _MAPPED.get(cls)
        allowed = {"SaveVideo": "filename_prefix", "H3SaveHold": "file", "H3LivePreview": "folder"}.get(canon, "file" if canon in _READ_BUCKETS else None)
        _check_inputs(nid, cls, inputs, allowed)
        if canon == "SaveVideo":
            saves.append((nid, inputs))
        elif canon == "H3SaveHold":
            hold_nodes.append((nid, inputs))
        elif canon == "H3LivePreview":
            previews.append((nid, inputs))
        elif canon in _READ_BUCKETS:
            reads.append((nid, canon, inputs))

    if len(saves) != 1 or len(hold_nodes) > 1 or len(previews) > 1:
        raise UnsupportedGraph("graph must have 1 SaveVideo and at most 1 H3SaveHold and 1 H3LivePreview")

    save_id, save_in = saves[0]
    project, _, raw_take = _project_file(save_in.get("filename_prefix"), ("clips",))
    project, take = _project_and_take(project, raw_take, UnsupportedGraph)
    rewrites: dict[str, tuple[str, str]] = {save_id: ("filename_prefix", f"{WORKER_ROOT}/{tok}/out/clips/{take}")}

    if hold_nodes:
        hid, hin = hold_nodes[0]
        hp, _, hname = _project_file(hin.get("file"), ("clips",))
        if hp != project or hname != f"{take}{holds.HOLD_SUFFIX}":
            raise UnsupportedGraph("H3SaveHold file does not match SaveVideo take")
        rewrites[hid] = ("file", f"{WORKER_ROOT}/{tok}/out/clips/{hname}")
    if previews:
        pid, pin = previews[0]
        if _rel_parts(pin.get("folder"), UnsupportedGraph) != (PROJECTS_ROOT, project, "preview"):
            raise UnsupportedGraph(f"invalid H3LivePreview folder: {pin.get('folder')!r}")
        rewrites[pid] = ("folder", f"{WORKER_ROOT}/{tok}/preview")

    _safe_path(local, (PROJECTS_ROOT, project, "clips"), exist=False, is_dir=True, exc=UnsupportedGraph)

    staged: dict[tuple[str, str], Path] = {}
    for nid, canon, inputs in reads:
        rp, bucket, name = _project_file(inputs.get("file"), _READ_BUCKETS[canon])
        if rp != project or name.endswith(holds.HOLD_SUFFIX):
            raise UnsupportedGraph(f"node {nid} references disallowed file {inputs.get('file')!r}")
        staged.setdefault((bucket, name), _safe_path(local, (PROJECTS_ROOT, project, bucket, name), exc=UnsupportedGraph))
        rewrites[nid] = ("file", f"{WORKER_ROOT}/{tok}/in/{bucket}/{name}")
        if canon == "H3LoadTake" or (canon == "H3LoadClip" and not bool(inputs.get("reference_only", False))):
            hname = _segment(holds.hold_path(name), UnsupportedGraph)
            if holds.hold_path(f"{PROJECTS_ROOT}/{project}/{bucket}/{name}") != f"{PROJECTS_ROOT}/{project}/{bucket}/{hname}":
                raise UnsupportedGraph(f"non-canonical take filename for hold: {name!r}")
            try:
                staged.setdefault((bucket, hname), _safe_path(local, (PROJECTS_ROOT, project, bucket, hname), exc=UnsupportedGraph))
            except FileNotFoundError:
                if canon == "H3LoadTake":
                    raise

    token_dir = _safe_path(worker, (WORKER_ROOT,), is_dir=True, mkdir=True) / tok
    try:
        os.lstat(token_dir)
    except FileNotFoundError:
        pass
    else:
        raise FileExistsError(f"worker staging directory already exists: {WORKER_ROOT}/{tok}")

    os.mkdir(token_dir)
    try:
        _safe_path(worker, (WORKER_ROOT, tok, "out", "clips"), is_dir=True, mkdir=True)
        if previews:
            _safe_path(worker, (WORKER_ROOT, tok, "preview"), is_dir=True, mkdir=True)
        for (bucket, name), src in staged.items():
            dst_dir = _safe_path(worker, (WORKER_ROOT, tok, "in", bucket), is_dir=True, mkdir=True)
            _copy_atomic(src, dst_dir / name, link_exc=UnsupportedGraph)
    except BaseException:
        shutil.rmtree(token_dir, ignore_errors=True)
        raise

    out_graph = copy.deepcopy(graph)
    for nid, (key, val) in rewrites.items():
        out_graph[nid]["inputs"][key] = val
    return out_graph, {"token": tok, "project": project, "take": take, "hold": bool(hold_nodes), "save_node": save_id}


def _check_history(entry: Any, save_node: str, filename: str, subfolder: str) -> None:
    if not isinstance(entry, dict) or not isinstance(entry.get("outputs"), dict):
        raise ValueError("history_entry must be a dictionary with outputs")
    status = entry.get("status")
    if isinstance(status, dict) and (
        status.get("status_str") == "error"
        or any(isinstance(m, (list, tuple)) and m and m[0] in ("execution_error", "execution_interrupted") for m in (status.get("messages") or ()))
    ):
        raise ValueError("worker history reported execution failure")
    matched = False
    for nid, out in entry["outputs"].items():
        if not isinstance(out, dict):
            continue
        files = [f for v in out.values() if isinstance(v, list) for f in v if isinstance(f, dict) and f.get("filename") is not None]
        if not files:
            continue
        if nid != save_node or len(files) != 1 or files[0].get("type") not in (None, "output") or files[0].get("filename") != filename or str(files[0].get("subfolder") or "").replace("\\", "/") != subfolder:
            raise ValueError(f"unexpected worker history outputs on node {nid!r}")
        matched = True
    if not matched:
        raise ValueError(f"worker history missing SaveVideo output on node {save_node!r}")


def collect_media(
    media_dict: dict[str, Any],
    local_root: str | os.PathLike[str],
    worker_root: str | os.PathLike[str],
    saved_file_dict: dict[str, Any],
    history_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and atomically copy worker outputs to local_root (hold first, final video last)."""
    if not isinstance(media_dict, dict) or not isinstance(saved_file_dict, dict):
        raise ValueError("media_dict and saved_file_dict must be dictionaries")
    tok = _token(media_dict.get("token"))
    project, take = _project_and_take(media_dict.get("project"), media_dict.get("take"))
    want_hold, save_node = media_dict.get("hold"), media_dict.get("save_node")
    if not isinstance(want_hold, bool) or not isinstance(save_node, str) or not save_node:
        raise ValueError("invalid media_dict fields")

    local, worker = _roots(local_root, worker_root)
    worker_sub = f"{WORKER_ROOT}/{tok}/out/clips"
    raw_sub = saved_file_dict.get("subfolder")
    if saved_file_dict.get("type") not in (None, "output") or not isinstance(raw_sub, str) or raw_sub.replace("\\", "/") != worker_sub:
        raise ValueError("saved_file_dict does not match worker output directory")

    filename = _segment(saved_file_dict.get("filename"))
    stem, ext = os.path.splitext(filename)
    hold_name = f"{take}{holds.HOLD_SUFFIX}"
    if (not ext or ext.lower() in (".tmp", ".safetensors") or filename.endswith(holds.HOLD_SUFFIX)
            or (stem != take and not re.fullmatch(re.escape(take) + r"_\d+_?", stem))
            or (want_hold and holds.hold_path(filename) != hold_name)):
        raise ValueError(f"saved video filename {filename!r} does not match canonical take {take!r}")

    if history_entry is not None:
        _check_history(history_entry, save_node, filename, worker_sub)

    worker_video = _safe_path(worker, (WORKER_ROOT, tok, "out", "clips", filename))
    worker_hold = _safe_path(worker, (WORKER_ROOT, tok, "out", "clips", hold_name)) if want_hold else None
    local_clips = _safe_path(local, (PROJECTS_ROOT, project, "clips"), is_dir=True, mkdir=True)

    if worker_hold is not None:
        _copy_atomic(worker_hold, local_clips / hold_name)
    _copy_atomic(worker_video, local_clips / filename)

    result = dict(saved_file_dict)
    result.update(filename=filename, subfolder=f"{PROJECTS_ROOT}/{project}/clips")
    result.setdefault("type", "output")
    return result


def discard_media(media_dict: dict[str, Any], worker_root: str | os.PathLike[str]) -> None:
    """Safely remove ``<worker_root>/h3take_worker/<token>`` without following symlinks."""
    if not isinstance(media_dict, dict):
        raise ValueError("media_dict must be a dictionary")
    tok = _token(media_dict.get("token"))
    worker = _root_dir(worker_root, "worker_root")
    try:
        token_dir = _safe_path(worker, (WORKER_ROOT, tok), exist=True, is_dir=True)
    except FileNotFoundError:
        return
    shutil.rmtree(token_dir)
