from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from .revisions import list_revision_requests
from .util import ActionCutError, now_iso, read_json, write_json, write_text


def _payload_from_review(project_dir: Path) -> dict[str, Any]:
    path = project_dir / "review" / "index.html"
    if not path.is_file():
        raise ActionCutError(f"缺少检视页：{path}")
    html = path.read_text(encoding="utf-8")
    match = re.search(r"const D=(\{.*?\}); const \$=", html, re.S)
    if not match:
        raise ActionCutError(f"无法从检视页读取数据：{path}")
    return json.loads(match.group(1))


def _link_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def publish_dates_gallery(
    parent_dir: Path,
    dates: list[dict[str, Any]],
    *,
    archive_project: Path | None = None,
    title: str = "分日期手帐粗剪",
) -> dict[str, Any]:
    """Build one review landing page for multiple independently edited dates.

    Each entry needs slug, date, project (relative to parent_dir), source_files
    and review_url. Child projects remain independently reviewable; this only
    links their 720P proxies, posters and summaries.
    """
    parent_dir = Path(parent_dir).resolve()
    review_dir = parent_dir / "review"
    review_dir.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    for entry in dates:
        child = (parent_dir / entry["project"]).resolve()
        if parent_dir not in child.parents:
            raise ActionCutError("日期项目必须位于集合目录内。")
        d = _payload_from_review(child)
        manifest = d["manifest"]
        stats = d.get("stats", {})
        preview = d["preview"]
        slug = str(entry["slug"])
        _link_file(child / "review" / "preview.mp4", review_dir / "videos" / f"{slug}.mp4")
        _link_file(child / "review" / "poster.jpg", review_dir / "assets" / f"{slug}_poster.jpg")
        contact = child / "review" / "contact_sheet.jpg"
        if contact.is_file():
            _link_file(contact, review_dir / "assets" / f"{slug}_contact.jpg")
        approval = d.get("approval") or {}
        a_state = approval.get("status", "pending") if approval.get("effective") else "pending"
        rev = d.get("revision") or {}
        items.append(
            {
                "slug": slug,
                "date": entry["date"],
                "title": d.get("title", entry["date"]),
                "video": f"videos/{slug}.mp4",
                "poster": f"assets/{slug}_poster.jpg",
                "contact": f"assets/{slug}_contact.jpg" if contact.is_file() else "",
                "duration": preview["duration"],
                "width": preview["width"],
                "height": preview["height"],
                "fps": preview["fps"],
                "clip_count": stats.get("clip_count") or d.get("jianying", {}).get("clip_count"),
                "target_seconds": stats.get("target_seconds") or d.get("jianying", {}).get("target_seconds"),
                "source_duration": stats.get("source_duration"),
                "source_clip_count": stats.get("source_clip_count"),
                "source_files": entry["source_files"],
                "review_url": entry.get("review_url", ""),
                "approval": a_state,
                "revision": rev.get("current_label", "v1"),
                "revision_status": rev.get("status", "unsubmitted"),
                "applied_summary": d.get("applied_summary", []),
                "note": d.get("note", ""),
                "preview_sha256": manifest.get("preview_sha256", ""),
            }
        )
    archive = None
    if archive_project is not None:
        ap = Path(archive_project).resolve()
        if (ap / "revisions" / "state.json").is_file():
            archive_state = read_json(ap / "revisions" / "state.json")
            archive = {
                "title": "六条合并试验版（已归档）",
                "reason": "用户在查看成片后发现素材来自不同日期，要求改为每天一条、每条≤180秒。旧版仅留作历史回顾，不再作为交付。",
                "current_label": archive_state.get("current_label"),
                "requests": list_revision_requests(ap),
            }
    payload = {
        "title": title,
        "generated_at": now_iso(),
        "dates": items,
        "archive": archive,
    }
    template = Path(__file__).with_name("review_dates_template.html").read_text(encoding="utf-8")
    embedded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    write_text(review_dir / "index.html", template.replace("__GALLERY_DATA__", embedded))
    project_path = parent_dir / "project.json"
    if not project_path.is_file():
        write_json(project_path, {"schema_version": 1, "tool": "ActionCut", "version": "0.1.0-beta.2", "name": title, "kind": "multi-date-gallery", "created_at": now_iso()})
    write_json(parent_dir / "dates_review.json", payload)
    return payload
