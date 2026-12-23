"""Collect every editing requirement the user has submitted for a project.

ActionCut keeps user requirements in several places (intake form, brief,
published applied rules, revision requests, and rejected review decisions).
This module gathers them into one chronological, lossless list so a review
page, CLI, or test can show *all* submitted editing requirements at once.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .util import now_iso, read_json, write_json
from .revisions import list_revision_requests

_SOURCE_LABELS = {
    "intake": "初始需求采集",
    "brief": "剪辑 brief",
    "applied": "本版采用的剪辑要求",
    "revision": "修改意见",
    "decision": "审核退回意见",
}


def _safe_read_json(path: Path) -> dict[str, Any] | None:
    try:
        if path.is_file():
            data = read_json(path)
            return data if isinstance(data, dict) else None
    except Exception:
        return None
    return None


def _brief_requirements(brief: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn a structured brief into readable, individual requirement lines."""
    out: list[dict[str, Any]] = []

    def add(label: str, value: Any) -> None:
        if value is None or value == "":
            return
        if isinstance(value, (dict, list)):
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        else:
            text = str(value)
        out.append({"label": label, "text": text})

    add("成片标题", brief.get("title"))
    add("主题 / 风格", brief.get("theme"))
    add("原话要点 / 备注", brief.get("notes"))
    target = brief.get("target_duration")
    if target is not None:
        mode = brief.get("target_mode") or "at_most"
        mode_text = {"at_most": "不超过", "exact": "精确等于"}.get(mode, mode)
        add("目标时长", f"{mode_text} {target} 秒")
    speed = brief.get("speed_range")
    if speed:
        add("倍速范围", f"{speed[0]}× – {speed[-1]}×")
    add("允许为时长舍弃普通动作", "是" if brief.get("allow_drop_ordinary") else "否")
    policy = brief.get("policy") or {}
    if isinstance(policy, dict):
        role_names = {"important": "重要动作", "ordinary": "普通动作", "redundant": "冗余动作", "context": "语境段"}
        for role, rule in policy.items():
            if isinstance(rule, dict):
                parts = [f"{k}={v}" for k, v in rule.items() if v is not None]
                add(role_names.get(role, role), "；".join(parts))
    add("保留原声", "是" if brief.get("keep_original_audio") else "否")
    add("构图方式", brief.get("framing"))
    return out


def _applied_from_review_html(project_dir: Path) -> list[str]:
    """Fallback: read applied_summary embedded in an already published review page."""
    html_path = project_dir / "review" / "index.html"
    if not html_path.is_file():
        return []
    try:
        html = html_path.read_text(encoding="utf-8")
    except OSError:
        return []
    match = re.search(r"const D=(\{.*?\});\s*const \$=", html, re.S)
    if not match:
        return []
    try:
        payload = json.loads(match.group(1))
    except (ValueError, TypeError):
        return []
    items = payload.get("applied_summary") or []
    return [str(x) for x in items if str(x).strip()]


def collect_all_requirements(project_dir: Path) -> dict[str, Any]:
    """Return every submitted editing requirement, in submission order.

    Nothing is deduplicated away: if the user submitted the same sentence
    twice, both submissions are preserved and the later one is flagged.
    """
    project_dir = Path(project_dir).resolve()
    entries: list[dict[str, Any]] = []

    def append(source: str, text: str, *, label: str = "", submitted_at: str = "", reviewer: str = "", status: str = "", request_id: str = "", version: str = "", result_note: str = "") -> None:
        clean = str(text or "").strip()
        if not clean:
            return
        entries.append(
            {
                "_order": len(entries),
                "source": source,
                "source_label": _SOURCE_LABELS.get(source, source),
                "label": label or _SOURCE_LABELS.get(source, source),
                "text": clean,
                "submitted_at": submitted_at,
                "reviewer": reviewer,
                "status": status,
                "request_id": request_id,
                "version": version,
                "result_note": result_note,
            }
        )

    # 1. Original free-text requirements from intake / normalized file.
    intake = _safe_read_json(project_dir / "intake.json")
    if intake:
        append("intake", intake.get("requirements_text") or "", label="初始文字要求", submitted_at=intake.get("submitted_at") or "", reviewer=intake.get("reviewer") or "")
    norm = project_dir / "requirements.normalized.md"
    if norm.is_file():
        try:
            text = norm.read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text and not any(e["source"] == "intake" and e["text"] == text for e in entries):
            append("intake", text, label="导入并整理的要求原文")

    # 2. Structured brief.
    brief = _safe_read_json(project_dir / "brief.json")
    if brief:
        for item in _brief_requirements(brief):
            append("brief", item["text"], label=item["label"], submitted_at=brief.get("updated_at") or "")

    # 3. Applied rules of this version (published with the Jianying review page).
    applied = _safe_read_json(project_dir / "revisions" / "applied_requirements.json")
    applied_items = (applied or {}).get("items") or []
    applied_version = str((applied or {}).get("version") or "")
    applied_at = str((applied or {}).get("published_at") or "")
    if not applied_items:
        applied_items = _applied_from_review_html(project_dir)
    for text in applied_items:
        append("applied", text, label="本版实际采用的剪辑要求", submitted_at=applied_at, version=applied_version)

    # 4. Every submitted revision request (including active / partial / completed).
    for req in list_revision_requests(project_dir):
        status = str(req.get("status") or "modifying")
        status_text = {"completed": "已修改", "partial": "部分修改", "modifying": "修改中"}.get(status, status)
        label = "时长自动重剪需求" if req.get("auto_recut") else "修改意见"
        version = str(req.get("result_label") or (f"v{req.get('to_version')}" if req.get("to_version") else ""))
        if status == "partial":
            status_text += "（未全部落实）"
        append(
            "revision",
            req.get("note") or "",
            label=label,
            submitted_at=req.get("submitted_at") or "",
            reviewer=req.get("reviewer") or "",
            status=status_text,
            request_id=req.get("request_id") or "",
            version=version,
            result_note=req.get("result_note") or "",
        )
        dur = req.get("duration_request")
        if isinstance(dur, dict):
            mode = dur.get("mode") or "at_most"
            target = dur.get("target_seconds")
            extra = [f"时长模式={mode}", f"目标={target}s" if target is not None else "不设时长限制"]
            if dur.get("allow_speedup"):
                extra.append(f"允许提速至 {dur.get('max_speed', '?')}×")
            if dur.get("allow_drop_ordinary"):
                extra.append("允许舍弃低重要性普通动作")
            append(
                "revision",
                "；".join(extra),
                label="时长自动重剪参数",
                submitted_at=req.get("submitted_at") or "",
                reviewer=req.get("reviewer") or "",
                status=status_text,
                request_id=req.get("request_id") or "",
                version=version,
            )

    # 5. Rejected review decisions (only if they carry an opinion).
    for path in (project_dir / "approval.json", project_dir / "review" / "decision.json"):
        rec = _safe_read_json(path)
        if rec and rec.get("decision") == "rejected" and str(rec.get("note") or "").strip():
            note = str(rec["note"]).strip()
            if not any(e["source"] == "decision" and e["text"] == note for e in entries):
                append(
                    "decision",
                    note,
                    label="审核退回意见",
                    submitted_at=rec.get("decided_at") or "",
                    reviewer=rec.get("reviewer") or "",
                    status="已退回",
                )

    # Stable chronological order; undated baseline requirements always come first.
    # Within the same second, preserve the exact order in which records were written.
    entries.sort(key=lambda e: (0 if not e["submitted_at"] else 1, e["submitted_at"], e["_order"]))
    seen: dict[str, int] = {}
    for idx, entry in enumerate(entries, 1):
        entry.pop("_order", None)
        entry["seq"] = idx
        key = entry["text"]
        if key in seen:
            entry["duplicate_of"] = seen[key]
        else:
            seen[key] = idx
    return {
        "schema_version": 1,
        "project_dir": str(project_dir),
        "generated_at": now_iso(),
        "total": len(entries),
        "by_source": {src: sum(1 for e in entries if e["source"] == src) for src in _SOURCE_LABELS},
        "all": entries,
    }


def format_requirements_text(data: dict[str, Any]) -> str:
    """Render the collected requirements as a readable Chinese checklist."""
    rows = data.get("all") or []
    if not rows:
        return "尚未提交任何剪辑要求。"
    lines = [f"已提交的全部剪辑要求（共 {len(rows)} 条）：", ""]
    for row in rows:
        head = f"{row['seq']:02d}. [{row['source_label']}] {row['label']}"
        meta = []
        if row.get("reviewer"):
            meta.append(f"提出人：{row['reviewer']}")
        if row.get("submitted_at"):
            meta.append(f"时间：{row['submitted_at']}")
        if row.get("status"):
            meta.append(f"状态：{row['status']}")
        if row.get("request_id"):
            meta.append(f"编号：{row['request_id']}")
        if row.get("version"):
            meta.append(f"版本：{row['version']}")
        if meta:
            head += "（" + " · ".join(meta) + "）"
        lines.append(head)
        lines.append(f"    {row['text']}")
        if row.get("result_note"):
            lines.append(f"    结果说明：{row['result_note']}")
        lines.append("")
    return "\n".join(lines).rstrip()


def save_applied_requirements(project_dir: Path, applied_summary: list[str], *, version: str) -> Path:
    """Persist the applied rules of a published version for later recall."""
    project_dir = Path(project_dir).resolve()
    out_dir = project_dir / "revisions"
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": 1, "version": version, "published_at": now_iso(), "items": [str(x) for x in applied_summary if str(x).strip()]}
    path = out_dir / "applied_requirements.json"
    write_json(path, payload)
    snapshot_dir = out_dir / "applied"
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    safe_version = re.sub(r"[^0-9A-Za-z_.-]", "_", version) or "v1"
    write_json(snapshot_dir / f"{safe_version}.json", payload)
    return path
