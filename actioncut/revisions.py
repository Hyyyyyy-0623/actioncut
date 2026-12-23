from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from .util import ActionCutError, now_iso, read_json, write_json


def state_path(project_dir: Path) -> Path:
    return Path(project_dir).resolve() / "revisions" / "state.json"


def _base_state(version: int = 1, summary: str = "") -> dict[str, Any]:
    now = now_iso()
    return {
        "schema_version": 1,
        "current_version": int(version),
        "current_label": f"v{int(version)}",
        "status": "unsubmitted",  # unsubmitted | modifying | modified
        "active_request": None,
        "last_published": {"version": int(version), "label": f"v{int(version)}", "published_at": now, "summary": summary},
        "history": [{"version": int(version), "label": f"v{int(version)}", "status": "published", "at": now, "summary": summary}],
        "updated_at": now,
    }


def get_revision_state(project_dir: Path) -> dict[str, Any]:
    path = state_path(project_dir)
    if not path.is_file():
        state = _base_state()
        write_json(path, state)
        return state
    return read_json(path)


def ensure_revision_state(project_dir: Path, *, summary: str = "") -> dict[str, Any]:
    path = state_path(project_dir)
    if not path.is_file():
        state = _base_state(1, summary)
        write_json(path, state)
        return state
    return read_json(path)


def record_revision_request(
    project_dir: Path,
    *,
    reviewer: str,
    note: str,
    auto_recut: bool = False,
    duration_request: dict[str, Any] | None = None,
) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    state = get_revision_state(project_dir)
    if state["status"] == "modifying":
        raise ActionCutError("有一个修改请求正在处理中，请等待“已修改”版本后再提交新的修改。")
    reviewer = str(reviewer or "").strip()
    note = str(note or "").strip()
    if not reviewer:
        raise ActionCutError("请填写提出修改的人。")
    if len(reviewer) > 80:
        raise ActionCutError("修改提出人不能超过80个字符。")
    if len(note) > 1200:
        raise ActionCutError("修改需求不能超过1200个字符。")
    if not note and not auto_recut:
        raise ActionCutError("请填写修改需求，或使用时长控制的自动重剪入口。")
    request_id = f"REQ-{uuid.uuid4().hex[:8].upper()}"
    target_version = int(state["current_version"]) + 1
    approval_path = project_dir / "approval.json"
    if approval_path.is_file():
        archive = project_dir / "revisions" / "archived_approvals"
        archive.mkdir(parents=True, exist_ok=True)
        approval_path.replace(archive / f"approval_before_{request_id}.json")
    request = {
        "request_id": request_id,
        "from_version": state["current_version"],
        "to_version": target_version,
        "submitted_at": now_iso(),
        "reviewer": reviewer,
        "note": note,
        "auto_recut": bool(auto_recut),
        "duration_request": duration_request if auto_recut else None,
        "status": "modifying",
        "progress_message": "修改中：已提交给剪映剪辑工作流，等待处理",
    }
    state["status"] = "modifying"
    state["active_request"] = request
    state["updated_at"] = now_iso()
    state["history"].append({"version": target_version, "label": f"v{target_version}", "status": "modifying", "at": request["submitted_at"], "request_id": request_id})
    write_json(state_path(project_dir), state)
    req_dir = project_dir / "revisions" / "requests"
    write_json(req_dir / f"{request_id}.json", request)
    write_json(req_dir / "latest.json", request)
    return state


def update_revision_progress(project_dir: Path, message: str) -> dict[str, Any]:
    state = get_revision_state(project_dir)
    if state["status"] == "modifying" and state.get("active_request"):
        state["active_request"]["progress_message"] = message
        state["updated_at"] = now_iso()
        write_json(state_path(project_dir), state)
    return state


def resume_partial_revision(project_dir: Path, *, progress_message: str) -> dict[str, Any]:
    """Continue a partially completed request after the user asks to keep going.

    The same request ID is kept (it is the same opinion).  The already
    published partial version stays in history; the next publish gets vN+1.
    """
    project_dir = Path(project_dir).resolve()
    state = get_revision_state(project_dir)
    if state.get("status") == "modifying":
        return state
    last = state.get("last_request") or {}
    if state.get("status") != "modified" or last.get("status") != "partial":
        raise ActionCutError("当前没有可继续处理的部分完成请求。")
    req = dict(last)
    old_version = int(state["current_version"])
    req.pop("result_label", None)
    req.pop("result_version", None)
    req.pop("completed_at", None)
    if req.get("result_note"):
        req["previous_result_note"] = req.pop("result_note")
    req["from_version"] = old_version
    req["to_version"] = old_version + 1
    req["status"] = "modifying"
    req["progress_message"] = progress_message
    req["resumed_at"] = now_iso()
    state["status"] = "modifying"
    state["active_request"] = req
    state["updated_at"] = req["resumed_at"]
    state["history"].append({"version": old_version + 1, "label": f"v{old_version + 1}", "status": "modifying", "at": req["resumed_at"], "request_id": req["request_id"]})
    write_json(state_path(project_dir), state)
    req_dir = project_dir / "revisions" / "requests"
    write_json(req_dir / f"{req['request_id']}.json", req)
    write_json(req_dir / "latest.json", req)
    return state


def finalize_revision_published(
    project_dir: Path,
    *,
    summary: str,
    preview_sha256: str = "",
    partial: bool = False,
    result_note: str = "",
) -> dict[str, Any]:
    """Mark a pending modification as complete and assign the next version.

    Call after a new preview/export and manifest have replaced the old ones.
    If there is no pending modifying request, leave the published version
    unchanged (idempotent for UI-only republishes).
    """
    project_dir = Path(project_dir).resolve()
    state = get_revision_state(project_dir)
    if state["status"] != "modifying":
        return state
    req = state.get("active_request") or {}
    new_version = int(state["current_version"]) + 1
    now = now_iso()
    state["current_version"] = new_version
    state["current_label"] = f"v{new_version}"
    state["status"] = "modified"
    state["last_published"] = {"version": new_version, "label": f"v{new_version}", "published_at": now, "summary": summary, "preview_sha256": preview_sha256}
    if req:
        req["status"] = "partial" if partial else "completed"
        req["completed_at"] = now
        req["result_version"] = new_version
        req["result_label"] = f"v{new_version}"
        if result_note:
            req["result_note"] = result_note
        req_path = project_dir / "revisions" / "requests" / f"{req.get('request_id')}.json"
        if req.get("request_id") and req_path.parent.is_dir():
            write_json(req_path, req)
            write_json(req_path.parent / "latest.json", req)
        state["last_request"] = req
    state["result_status"] = "partial" if partial else "complete"
    state["active_request"] = None
    state["updated_at"] = now
    state["history"].append({"version": new_version, "label": f"v{new_version}", "status": "published", "at": now, "summary": summary, "preview_sha256": preview_sha256, "request_id": req.get("request_id")})
    write_json(state_path(project_dir), state)
    return state


def list_revision_requests(project_dir: Path) -> list[dict[str, Any]]:
    """Return every submitted revision request, oldest first, for UI recall."""
    project_dir = Path(project_dir).resolve()
    state = get_revision_state(project_dir)
    records: dict[str, dict[str, Any]] = {}
    req_dir = project_dir / "revisions" / "requests"
    if req_dir.is_dir():
        for path in sorted(req_dir.glob("REQ-*.json")):
            try:
                rec = read_json(path)
            except Exception:
                continue
            rid = str(rec.get("request_id") or path.stem)
            rec["request_id"] = rid
            records[rid] = rec
    # State is authoritative for the active and most recently completed request.
    last = state.get("last_request")
    if last and last.get("request_id"):
        rid = last["request_id"]
        if last.get("status") in {"completed", "partial"}:
            records[rid] = dict(records.get(rid, {}), **last)
    active = state.get("active_request")
    if active and active.get("request_id"):
        rid = active["request_id"]
        records[rid] = dict(active)
    # Infer completion for older finalized requests from the published history.
    for hist in state.get("history") or []:
        rid = hist.get("request_id")
        if rid and rid in records and hist.get("status") == "published" and records[rid].get("status") == "modifying":
            if not active or active.get("request_id") != rid:
                records[rid]["status"] = "completed"
                records[rid]["completed_at"] = hist.get("at") or records[rid].get("completed_at")
                records[rid]["result_version"] = hist.get("version")
                records[rid]["result_label"] = hist.get("label")
    for rid, rec in records.items():
        versions = [h.get("version") for h in (state.get("history") or []) if h.get("request_id") == rid and isinstance(h.get("version"), int)]
        if versions:
            rec["origin_version"] = min(versions) - 1
    return sorted(records.values(), key=lambda r: (r.get("submitted_at") or "", r.get("origin_version") or r.get("from_version") or 0, r.get("request_id") or ""))
