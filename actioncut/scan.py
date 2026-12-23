from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .util import (
    ActionCutError,
    find_ffmpeg,
    ffprobe_json,
    now_iso,
    parse_fraction,
    read_json,
    run_process,
    write_json,
)


VIDEO_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".mkv",
    ".m4v",
    ".avi",
    ".webm",
    ".mts",
    ".m2ts",
    ".3gp",
    ".mpg",
    ".mpeg",
    ".wmv",
    ".ts",
}


def _hidden_or_junk(name: str) -> bool:
    return name.startswith(".") or name.lower() in {"system volume information", "$recycle.bin", "__macosx"}


def discover_videos(source_dir: Path, *, recursive: bool = True, exclude: Path | None = None) -> list[Path]:
    source_dir = source_dir.resolve()
    if not source_dir.is_dir():
        raise ActionCutError(f"素材文件夹不存在：{source_dir}")
    excluded = exclude.resolve() if exclude else None
    found: list[Path] = []
    if recursive:
        for current, dirs, files in os.walk(source_dir):
            current_path = Path(current)
            if excluded and current_path.resolve() == excluded:
                dirs[:] = []
                continue
            dirs[:] = sorted(
                [
                    d
                    for d in dirs
                    if not _hidden_or_junk(d) and not (excluded and (current_path / d).resolve() == excluded)
                ],
                key=str.casefold,
            )
            for name in sorted(files, key=str.casefold):
                if not _hidden_or_junk(name) and Path(name).suffix.lower() in VIDEO_EXTENSIONS:
                    found.append(current_path / name)
    else:
        for item in sorted(source_dir.iterdir(), key=lambda p: p.name.casefold()):
            if item.is_file() and not _hidden_or_junk(item.name) and item.suffix.lower() in VIDEO_EXTENSIONS:
                found.append(item)
    return [p.resolve() for p in found]


def probe_video(path: Path) -> dict[str, Any]:
    path = Path(path).resolve()
    data = ffprobe_json(path)
    streams = data.get("streams", []) or []
    fmt = data.get("format", {}) or {}
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise ActionCutError(f"文件没有可读视频流：{path}")
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    raw_width = int(video.get("width") or 0)
    raw_height = int(video.get("height") or 0)
    rotation: int | float = 0
    for side in video.get("side_data_list", []) or []:
        if isinstance(side, dict) and "rotation" in side:
            rotation = side["rotation"]
            break
    if not rotation:
        rotation = (video.get("tags") or {}).get("rotate", 0)
    try:
        rotation = int(float(rotation)) % 360
    except (TypeError, ValueError):
        rotation = 0
    display_width, display_height = (raw_height, raw_width) if rotation in (90, 270) else (raw_width, raw_height)
    duration_raw = fmt.get("duration") or video.get("duration") or 0
    try:
        duration = float(duration_raw)
    except (TypeError, ValueError):
        duration = 0.0
    fps = parse_fraction(video.get("avg_frame_rate")) or parse_fraction(video.get("r_frame_rate"))
    size_raw = fmt.get("size")
    try:
        size = int(size_raw) if size_raw is not None else path.stat().st_size
    except (TypeError, ValueError):
        size = path.stat().st_size
    return {
        "duration": round(duration, 6),
        "size_bytes": size,
        "format_name": fmt.get("format_name", ""),
        "bit_rate": int(fmt.get("bit_rate") or 0),
        "width": raw_width,
        "height": raw_height,
        "display_width": display_width,
        "display_height": display_height,
        "rotation": rotation,
        "aspect_ratio": "9:16" if display_height * 9 == display_width * 16 else ("16:9" if display_width * 9 == display_height * 16 else ("1:1" if display_width == display_height else f"{display_width}:{display_height}")),
        "fps": round(fps, 6) if fps else None,
        "video_codec": video.get("codec_name", ""),
        "pix_fmt": video.get("pix_fmt", ""),
        "has_audio": bool(audios),
        "audio_streams": [
            {
                "codec": a.get("codec_name", ""),
                "sample_rate": int(a.get("sample_rate") or 0) if str(a.get("sample_rate") or "").isdigit() else a.get("sample_rate", ""),
                "channels": a.get("channels"),
            }
            for a in audios
        ],
    }


def create_project(source_dir: Path, project_dir: Path, *, name: str | None = None, recursive: bool = True, force: bool = False) -> dict[str, Any]:
    source_dir = Path(source_dir).expanduser().resolve()
    project_dir = Path(project_dir).expanduser().resolve()
    project_file = project_dir / "project.json"
    if project_file.exists() and not force:
        raise ActionCutError(f"项目已存在：{project_file}。换一个 --project 路径，或显式加 --force 重新扫描。")
    if not source_dir.is_dir():
        raise ActionCutError(f"素材文件夹不存在：{source_dir}")
    project_dir.mkdir(parents=True, exist_ok=True)
    for sub in ("analysis", "plan", "review", "final", "logs", ".tmp"):
        (project_dir / sub).mkdir(exist_ok=True)
    paths = discover_videos(source_dir, recursive=recursive, exclude=project_dir)
    if not paths:
        raise ActionCutError(f"在素材文件夹里没找到视频：{source_dir}")
    entries: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for index, path in enumerate(paths, start=1):
        video_id = f"V{index:03d}"
        rel = os.path.relpath(path, source_dir).replace("\\", "/")
        try:
            info = probe_video(path)
            entries.append({"video_id": video_id, "path": str(path), "relative_path": rel, "filename": path.name, **info})
        except ActionCutError as exc:
            errors.append({"relative_path": rel, "error": str(exc)})
    if not entries:
        raise ActionCutError("找到了视频文件，但没有任何一个能被 ffprobe 读取。\n" + "\n".join(e["error"] for e in errors))
    project = {
        "schema_version": 1,
        "tool": "ActionCut",
        "version": "0.1.0-beta.2",
        "name": name or source_dir.name or "ActionCut Project",
        "source_dir": str(source_dir),
        "created_at": now_iso(),
        "recursive": recursive,
    }
    write_json(project_file, project)
    index = {
        "schema_version": 1,
        "source_dir": str(source_dir),
        "scanned_at": now_iso(),
        "video_count": len(entries),
        "total_duration": round(sum(v["duration"] for v in entries), 6),
        "videos": entries,
        "scan_errors": errors,
    }
    write_json(project_dir / "source_index.json", index)
    return {"project": project, "source_index": index, "project_dir": str(project_dir)}


def load_index(project_dir: Path) -> dict[str, Any]:
    return read_json(Path(project_dir) / "source_index.json")

