from __future__ import annotations

import json
import os
import shutil
from fractions import Fraction
from pathlib import Path
from typing import Any

from .util import (
    ActionCutError,
    ffprobe_json,
    find_ffmpeg,
    now_iso,
    run_process,
    sha256_file,
    write_json,
    write_text,
)


def publish_jianying_review(
    project_dir: Path,
    exported_video: Path,
    *,
    title: str,
    project_id: str,
    project_name: str,
    timeline_id: str,
    timeline_name: str,
    task_id: str,
    clip_count: int,
    target_seconds: float,
    applied_summary: list[str],
    note: str = "",
    source_duration: float | None = None,
    source_clip_count: int | None = None,
    advance_revision: bool = True,
    revision_partial: bool = False,
    revision_result_note: str = "",
) -> dict[str, Any]:
    """Turn a native Jianying review export into ActionCut's lean review page.

    The Jianying Editor Agent performs the rough cut.  This function only
    packages that exported inspection proxy with a small, non-bloated review
    UI and the same hash-bound approve/reject receipt used by ActionCut.
    """
    project_dir = Path(project_dir).resolve()
    exported_video = Path(exported_video).resolve()
    if not exported_video.is_file() or exported_video.stat().st_size < 1024:
        raise ActionCutError(f"剪映导出文件不存在或为空：{exported_video}")
    for sub in ("review", "plan", "logs", "final"):
        (project_dir / sub).mkdir(parents=True, exist_ok=True)
    project_path = project_dir / "project.json"
    if not project_path.is_file():
        write_json(
            project_path,
            {
                "schema_version": 1,
                "tool": "ActionCut",
                "version": "0.1.0-beta.2",
                "name": title,
                "source": "jianying-editor-native-export",
                "created_at": now_iso(),
            },
        )
    review_dir = project_dir / "review"
    preview_path = review_dir / "preview.mp4"
    if preview_path.exists():
        preview_path.unlink()
    try:
        os.link(exported_video, preview_path)
    except OSError:
        shutil.copy2(exported_video, preview_path)
    probe = ffprobe_json(preview_path)
    streams = probe.get("streams") or []
    fmt = probe.get("format") or {}
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    duration = float(fmt.get("duration") or 0)
    fps = float(Fraction(str(video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1")))
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    if width <= 0 or height <= 0 or duration <= 0:
        raise ActionCutError("剪映导出视频无法被 ffprobe 识别。")
    ffmpeg = find_ffmpeg()
    poster = review_dir / "poster.jpg"
    contact = review_dir / "contact_sheet.jpg"
    poster_at = min(1.0, max(0.0, duration / 10.0))
    run_process([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{poster_at:.3f}", "-i", preview_path, "-frames:v", "1", "-q:v", "2", poster])
    step = max(1.0, duration / 25.0)
    run_process(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", preview_path,
            "-vf", f"fps=1/{step:.5f},scale=200:-2:flags=lanczos,tile=5x5", "-frames:v", "1", "-q:v", "3", contact,
        ]
    )
    provenance = {
        "schema_version": 1,
        "kind": "jianying-native-export",
        "created_at": now_iso(),
        "title": title,
        "project_id": project_id,
        "project_name": project_name,
        "timeline_id": timeline_id,
        "timeline_name": timeline_name,
        "task_id": task_id,
        "clip_count": clip_count,
        "target_seconds": target_seconds,
        "exported_source": str(exported_video),
        "ffprobe": {
            "duration": round(duration, 6),
            "width": width,
            "height": height,
            "fps": round(fps, 6),
            "video_codec": video.get("codec_name"),
            "audio_codec": audio.get("codec_name"),
            "bytes": preview_path.stat().st_size,
        },
    }
    write_json(project_dir / "plan" / "edl.json", provenance)
    write_json(project_dir / "plan" / "jianying_export_provenance.json", provenance)
    manifest = {
        "schema_version": 1,
        "title": title,
        "published_at": now_iso(),
        "source": "jianying-native-export",
        "edl_sha256": sha256_file(project_dir / "plan" / "edl.json"),
        "preview_sha256": sha256_file(preview_path),
        "poster_sha256": sha256_file(poster),
        "contact_sheet_sha256": sha256_file(contact),
        "preview": {"file": "preview.mp4", "width": width, "height": height, "fps": round(fps, 3), "bytes": preview_path.stat().st_size, "duration": round(duration, 6), "video_codec": video.get("codec_name"), "audio_codec": audio.get("codec_name")},
        "target_output": {"width": 1080, "height": 1920, "aspect_ratio": "9:16", "fps": 30, "video_codec": "h264", "video_bitrate_kbps": 6000, "audio_codec": "aac", "container": "mp4", "pixel_format": "yuv420p"},
        "approval_required": True,
    }
    from .revisions import finalize_revision_published, get_revision_state, list_revision_requests

    rev = get_revision_state(project_dir)
    if rev.get("status") == "modifying" and advance_revision:
        rev = finalize_revision_published(
            project_dir,
            summary=f"剪映导出 · {clip_count} 段 · {duration:.3f}s",
            preview_sha256=manifest["preview_sha256"],
            partial=revision_partial,
            result_note=revision_result_note,
        )
    manifest["revision_version"] = rev["current_label"]
    write_json(review_dir / "review_manifest.json", manifest)
    from .requirements import collect_all_requirements, save_applied_requirements
    from .review import approval_state

    save_applied_requirements(project_dir, applied_summary, version=rev["current_label"])
    payload = {
        "title": title,
        "manifest": manifest,
        "approval": approval_state(project_dir),
        "preview": manifest["preview"],
        "revision": rev,
        "revision_history": list_revision_requests(project_dir),
        "all_requirements": collect_all_requirements(project_dir),
        "stats": {
            "output_duration": round(duration, 6),
            "clip_count": int(clip_count),
            "target_seconds": float(target_seconds),
            "source_duration": float(source_duration) if source_duration else None,
            "source_clip_count": int(source_clip_count) if source_clip_count else None,
            "rule_count": len(applied_summary),
        },
        "jianying": {
            "project_id": project_id,
            "project_name": project_name,
            "timeline_id": timeline_id,
            "timeline_name": timeline_name,
            "task_id": task_id,
            "clip_count": clip_count,
            "target_seconds": target_seconds,
            "unverified_note": "剪映任务回执 outcome=unverified：已完成落轨并原生导出，建议按此导出逐段检视。",
        },
        "applied_summary": applied_summary,
        "note": note,
    }
    template = Path(__file__).with_name("review_jianying_template.html").read_text(encoding="utf-8")
    embedded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    write_text(review_dir / "index.html", template.replace("__PAYLOAD__", embedded))
    return {"project_dir": str(project_dir), "manifest": manifest, "html": str(review_dir / "index.html")}
