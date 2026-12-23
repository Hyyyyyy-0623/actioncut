from __future__ import annotations

import json
import mimetypes
import shutil
import sys
import threading
from html import escape as html_escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .planner import ROLE_LABELS, validate_events
from .scan import load_index
from .util import (
    ActionCutError,
    ensure_project,
    now_iso,
    read_json,
    sha256_file,
    timecode,
    write_json,
    write_text,
)


def approval_state(project_dir: Path) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    approval_path = project_dir / "approval.json"
    manifest_path = project_dir / "review" / "review_manifest.json"
    if not approval_path.is_file():
        return {"status": "pending", "effective": False, "record": None}
    record = read_json(approval_path)
    if not manifest_path.is_file():
        return {"status": "stale", "effective": False, "record": record, "reason": "缺少 review_manifest.json"}
    manifest = read_json(manifest_path)
    edl_path = project_dir / "plan" / "edl.json"
    preview_path = project_dir / "review" / "preview.mp4"
    if not edl_path.is_file() or not preview_path.is_file():
        return {"status": "stale", "effective": False, "record": record, "reason": "EDL 或预览文件缺失"}
    if record.get("edl_sha256") != manifest.get("edl_sha256") or record.get("preview_sha256") != manifest.get("preview_sha256"):
        return {"status": "stale", "effective": False, "record": record, "reason": "审核回执与当前预览版本不一致"}
    if sha256_file(edl_path) != manifest.get("edl_sha256"):
        return {"status": "stale", "effective": False, "record": record, "reason": "EDL 在审核后发生变化，预览需要重新生成并复审"}
    if sha256_file(preview_path) != manifest.get("preview_sha256"):
        return {"status": "stale", "effective": False, "record": record, "reason": "预览文件在审核后变化，需要重新生成并复审"}
    if record.get("decision") == "approved":
        return {"status": "approved", "effective": True, "record": record}
    if record.get("decision") == "rejected":
        return {"status": "rejected", "effective": True, "record": record}
    return {"status": "stale", "effective": False, "record": record, "reason": "审核结论无效"}


def record_decision(project_dir: Path, *, decision: str, reviewer: str, note: str = "") -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    ensure_project(project_dir)
    if decision not in {"approved", "rejected"}:
        raise ActionCutError("审核结论必须是 approved 或 rejected。")
    reviewer = str(reviewer or "").strip()
    note = str(note or "").strip()
    if not reviewer:
        raise ActionCutError("请填写审阅人。")
    if len(reviewer) > 80:
        raise ActionCutError("审阅人名称不能超过 80 个字符。")
    if len(note) > 1000:
        raise ActionCutError("审阅意见不能超过 1000 个字符。")
    manifest_path = project_dir / "review" / "review_manifest.json"
    if not manifest_path.is_file():
        raise ActionCutError("还没有可审核的预览。请先运行 render-preview。")
    manifest = read_json(manifest_path)
    edl_path = project_dir / "plan" / "edl.json"
    preview_path = project_dir / "review" / "preview.mp4"
    if not edl_path.is_file() or not preview_path.is_file():
        raise ActionCutError("审核所需 EDL 或预览文件缺失。")
    if sha256_file(edl_path) != manifest.get("edl_sha256"):
        raise ActionCutError("EDL 与当前预览版本不一致，已拒绝写入审核回执。请重新 render-preview 后再审核。")
    if sha256_file(preview_path) != manifest.get("preview_sha256"):
        raise ActionCutError("预览文件与 review_manifest.json 不一致。请重新 render-preview。")
    record = {
        "schema_version": 1,
        "project": ensure_project(project_dir).get("name"),
        "title": manifest.get("title"),
        "decision": decision,
        "reviewer": reviewer,
        "note": note,
        "decided_at": now_iso(),
        "edl_sha256": manifest["edl_sha256"],
        "preview_sha256": manifest["preview_sha256"],
        "review_manifest_sha256": sha256_file(manifest_path),
        "requested_output": manifest.get("target_output"),
    }
    write_json(project_dir / "approval.json", record)
    write_json(project_dir / "review" / "decision.json", record)
    return approval_state(project_dir)


def _review_payload(project_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    project = ensure_project(project_dir)
    index = load_index(project_dir)
    edl = read_json(project_dir / "plan" / "edl.json")
    raw_events = read_json(project_dir / "plan" / "events_used.json")
    normalized = validate_events(raw_events, index)
    videos = {
        v["video_id"]: {
            "video_id": v["video_id"],
            "filename": v["filename"],
            "duration": v["duration"],
            "width": v.get("display_width", v.get("width")),
            "height": v.get("display_height", v.get("height")),
        }
        for v in index["videos"]
    }
    seg_by_event = {eid: s for s in edl["segments"] for eid in s["event_ids"]}
    drop_by_event = {d["event_id"]: d for d in edl["dropped"]}
    events = []
    for event in sorted(normalized, key=lambda e: (e["source_id"], e["start"])):
        outcome = "kept" if event["id"] in seg_by_event else "dropped"
        segment = seg_by_event.get(event["id"])
        dropped = drop_by_event.get(event["id"])
        events.append(
            {
                **event,
                "source_filename": videos[event["source_id"]]["filename"],
                "outcome": outcome,
                "speed": segment["speed"] if segment else None,
                "timeline_in": segment["timeline_in"] if segment else None,
                "timeline_out": segment["timeline_out"] if segment else None,
                "segment_id": segment["id"] if segment else None,
                "decision_reason": segment["reason"] if segment else (dropped["reason"] if dropped else "按规则移除"),
            }
        )
    sheets = []
    evidence_dir = project_dir / "review" / "evidence"
    if evidence_dir.is_dir():
        for path in sorted(evidence_dir.glob("*.jpg")):
            sheets.append({"file": f"evidence/{path.name}", "label": path.stem})
    brief_path = project_dir / "plan" / "brief_used.json"
    brief = read_json(brief_path) if brief_path.is_file() else {}
    ordinary_policy = ((brief.get("policy") or {}).get("ordinary") or {})
    return {
        "project": project.get("name"),
        "title": manifest.get("title", edl.get("title", "ActionCut")),
        "manifest": manifest,
        "edl": {
            "summary": edl["summary"],
            "output": edl["output"],
            "warnings": edl.get("warnings", []),
            "segments": edl["segments"],
            "brief_snapshot": edl.get("brief_snapshot", {}),
        },
        "events": events,
        "videos": list(videos.values()),
        "sheets": sheets,
        "approval": approval_state(project_dir),
        "duration_control": {
            "current_duration": edl["summary"]["output_duration"],
            "target_duration": brief.get("target_duration"),
            "target_mode": brief.get("target_mode", "at_most") if brief.get("target_duration") is not None else "unlimited",
            "target_tolerance": brief.get("target_tolerance", 0.1),
            "allow_speedup": bool(ordinary_policy.get("adjustable", False)),
            "allow_drop_ordinary": bool(brief.get("allow_drop_ordinary", False)),
            "max_speed": ordinary_policy.get("max_speed", 2.0),
        },
    }


def publish_review(project_dir: Path, preview_info: dict[str, Any]) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    review_dir = project_dir / "review"
    review_dir.mkdir(exist_ok=True)
    edl_path = project_dir / "plan" / "edl.json"
    preview_path = review_dir / "preview.mp4"
    poster_path = review_dir / "poster.jpg"
    if not preview_path.is_file() or not edl_path.is_file():
        raise ActionCutError("预览输出或 EDL 不存在，无法发布检阅页。")
    evidence_dir = review_dir / "evidence"
    if evidence_dir.exists():
        shutil.rmtree(evidence_dir)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    for signals_path in sorted((project_dir / "analysis").glob("V*/signals.json")):
        signals = read_json(signals_path)
        for index, sheet in enumerate(signals.get("contact_sheets", []), start=1):
            source_image = signals_path.parent / sheet["file"]
            if source_image.is_file():
                shutil.copy2(source_image, evidence_dir / f"{signals['video_id']}_sheet_{index:02d}.jpg")
    edl = read_json(edl_path)
    manifest = {
        "schema_version": 1,
        "title": edl.get("title", "ActionCut"),
        "published_at": now_iso(),
        "edl_sha256": sha256_file(edl_path),
        "preview_sha256": sha256_file(preview_path),
        "poster_sha256": sha256_file(poster_path) if poster_path.is_file() else None,
        "preview": {
            "file": "preview.mp4",
            "width": preview_info.get("width", 540),
            "height": preview_info.get("height", 960),
            "fps": preview_info.get("fps", 30),
            "bytes": preview_path.stat().st_size,
            "duration": edl["summary"]["output_duration"],
        },
        "target_output": edl["output"],
        "preview_crf": preview_info.get("crf", 23),
        "approval_required": True,
    }
    write_json(review_dir / "review_manifest.json", manifest)
    payload = _review_payload(project_dir, manifest)
    write_json(review_dir / "review_data.json", payload)
    template_path = Path(__file__).with_name("review_template.html")
    template = template_path.read_text(encoding="utf-8")
    embedded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = template.replace("__REVIEW_DATA__", embedded).replace("__TITLE__", html_escape(str(payload.get("title") or "ActionCut")))
    write_text(review_dir / "index.html", html)
    return manifest


def apply_duration_change(project_dir: Path, request: dict[str, Any]) -> dict[str, Any]:
    """Validate a duration-control request, replan, re-render and republish.

    This is intentionally conservative: an infeasible target is reported and
    leaves the current EDL/preview untouched.  Feasible changes create a new
    EDL + preview manifest, so an old approval automatically becomes stale.
    """
    from .planner import compile_edl, write_plan
    from .render import render_preview

    project_dir = Path(project_dir).resolve()
    brief_path = project_dir / "brief.json"
    plan_brief_path = project_dir / "plan" / "brief_used.json"
    manifest_path = project_dir / "review" / "review_manifest.json"
    if not manifest_path.is_file():
        return {"ok": False, "error": "当前项目没有已发布的预览，请先运行 render-preview。"}
    manifest = read_json(manifest_path)
    brief = read_json(brief_path if brief_path.is_file() else plan_brief_path)
    mode = str(request.get("mode") or "unlimited")
    if mode not in {"unlimited", "at_most", "exact"}:
        return {"ok": False, "error": "时长模式无效。"}
    if mode == "unlimited":
        brief["target_duration"] = None
        # Keep the user's original mode as default metadata, harmless when null.
        brief["target_mode"] = "at_most"
    else:
        try:
            target = float(request.get("target_seconds"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "目标时长必须是数字秒数。"}
        if not (0.1 <= target <= 24 * 3600):
            return {"ok": False, "error": "目标时长需在 0.1 秒到 24 小时之间。"}
        brief["target_duration"] = round(target, 3)
        brief["target_mode"] = mode
        brief["target_tolerance"] = 0.1 if target < 600 else 0.25
        brief["allow_drop_ordinary"] = bool(request.get("allow_drop_ordinary", False))
        allow_speedup = bool(request.get("allow_speedup", False))
        try:
            max_speed = float(request.get("max_speed") or 2.0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "最高倍速必须是数字。"}
        if not (1.01 <= max_speed <= 20):
            return {"ok": False, "error": "最高倍速需在 1.01× 到 20× 之间。"}
        policy = brief.setdefault("policy", {})
        ordinary = policy.setdefault("ordinary", {"action": "speed", "speed": 1.2})
        ordinary["action"] = "speed"
        ordinary["adjustable"] = allow_speedup
        if allow_speedup:
            ordinary["max_speed"] = round(max_speed, 4)
            ordinary.setdefault("min_speed", 1.0)
            brief["speed_range"] = [min(1.0, float((brief.get("speed_range") or [1.0, 10.0])[0])), max(max_speed, 10.0, float((brief.get("speed_range") or [1.0, 10.0])[1]))]
        # If speedup is not authorized but was authorized on a previous UI
        # iteration, reset only the adjustment flag, not the user's base rules.
        else:
            ordinary["adjustable"] = False
    events_data = read_json(project_dir / "plan" / "events_used.json")
    candidate_edl, _ = compile_edl(project_dir, brief, events_data)
    check = candidate_edl["summary"]["target_check"]
    if not check.get("feasible", False):
        warnings = candidate_edl.get("warnings") or ["当前规则下无法达到该目标时长。"]
        return {"ok": False, "error": "\n".join(warnings) + "\n\n可以调高目标时长、勾选允许提高普通动作倍速、或允许舍弃低优先级普通动作后再试。当前预览未被改动。"}
    # Persist feasible settings, rebuild EDL/report, render, then publish the
    # new manifest.  Old approval hashes no longer match the new files.
    write_json(brief_path, brief)
    edl = write_plan(project_dir, brief, events_data)
    old_preview = manifest.get("preview") or {}
    width = int(old_preview.get("width") or 360)
    height = int(old_preview.get("height") or 640)
    fps = int(old_preview.get("fps") or 30)
    crf = int(manifest.get("preview_crf") or 26)
    info = render_preview(project_dir, width=width, height=height, fps=fps, crf=crf)
    new_manifest = publish_review(project_dir, info)
    return {
        "ok": True,
        "message": f"已按新设置生成预览：{edl['summary']['output_duration']:.3f}s（{timecode(edl['summary']['output_duration'])}）。旧审核回执已失效。",
        "duration": edl["summary"]["output_duration"],
        "target_check": check,
        "preview_sha256": new_manifest["preview_sha256"],
        "edl_sha256": new_manifest["edl_sha256"],
    }


def serve_review(project_dir: Path, *, host: str = "127.0.0.1", port: int = 8765) -> None:
    project_dir = Path(project_dir).resolve()
    review_dir = (project_dir / "review").resolve()
    if not (review_dir / "index.html").is_file():
        raise ActionCutError("检阅页尚未生成。请先运行 render-preview。")
    duration_state: dict[str, Any] = {
        "running": False,
        "message": "就绪",
        "error": None,
        "result": None,
        "started_at": None,
        "finished_at": None,
    }

    class Handler(BaseHTTPRequestHandler):
        server_version = "ActionCutReview/0.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
            return

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _static(self, head_only: bool = False) -> None:
            parsed = urlparse(self.path)
            rel = unquote(parsed.path).lstrip("/") or "index.html"
            candidate = (review_dir / rel).resolve()
            try:
                candidate.relative_to(review_dir)
            except ValueError:
                self.send_error(403)
                return
            if candidate.is_dir():
                candidate = candidate / "index.html"
            if not candidate.is_file():
                self.send_error(404)
                return
            ctype = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
            if candidate.suffix.lower() == ".html":
                ctype = "text/html; charset=utf-8"
            elif candidate.suffix.lower() == ".json":
                ctype = "application/json; charset=utf-8"
            ctype_override = {
                ".mp4": "video/mp4",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".png": "image/png",
                ".svg": "image/svg+xml",
                ".json": "application/json; charset=utf-8",
            }.get(candidate.suffix.lower())
            if ctype_override:
                ctype = ctype_override
            if candidate.suffix.lower() == ".mp4":
                self._stream_file(candidate, ctype, head_only)
                return
            data = candidate.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only:
                self.wfile.write(data)

        def _stream_file(self, path: Path, ctype: str, head_only: bool = False) -> None:
            """Stream a media file, honoring HTTP Range so browsers can seek."""
            size = path.stat().st_size
            start, end, status = 0, size - 1, 200
            range_header = self.headers.get("Range")
            if range_header and range_header.strip().lower().startswith("bytes="):
                spec = range_header.strip()[6:].split(",", 1)[0].strip()
                try:
                    if spec.startswith("-"):
                        length = int(spec[1:] or 0)
                        if length <= 0:
                            raise ValueError
                        start, end = max(0, size - length), size - 1
                    else:
                        left, _, right = spec.partition("-")
                        start = int(left) if left else 0
                        end = min(size - 1, int(right)) if right else size - 1
                    if start < 0 or start > end or start >= size:
                        raise ValueError
                    status = 206
                except ValueError:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if head_only:
                return
            remaining = length
            try:
                with path.open("rb") as handle:
                    handle.seek(start)
                    while remaining > 0:
                        chunk = handle.read(min(256 * 1024, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # Browsers routinely abort old range requests while seeking.
                return

        def _serve_source(self, video_id: str, head_only: bool = False) -> None:
            """Stream a known source video with byte ranges for click-to-inspect."""
            try:
                index = load_index(project_dir)
                video = next((v for v in index.get("videos", []) if v.get("video_id") == video_id), None)
            except Exception:
                video = None
            if video is None:
                self.send_error(404)
                return
            path = Path(video["path"])
            if not path.is_file():
                self.send_error(404)
                return
            self._stream_file(path, "video/mp4", head_only)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/status":
                self._json(200, approval_state(project_dir))
                return
            if parsed.path == "/api/manifest":
                manifest_path = review_dir / "review_manifest.json"
                if not manifest_path.is_file():
                    self._json(404, {"error": "review manifest missing"})
                else:
                    self._json(200, read_json(manifest_path))
                return
            if parsed.path == "/api/duration/status":
                self._json(200, duration_state)
                return
            if parsed.path == "/api/revision/status":
                from .revisions import get_revision_state
                self._json(200, get_revision_state(project_dir))
                return
            if parsed.path == "/api/revisions/history":
                from .revisions import list_revision_requests
                self._json(200, {"requests": list_revision_requests(project_dir)})
                return
            if parsed.path == "/api/requirements":
                from .requirements import collect_all_requirements
                self._json(200, collect_all_requirements(project_dir))
                return
            if parsed.path.startswith("/source/"):
                self._serve_source(unquote(parsed.path[len("/source/"):]))
                return
            self._static(False)

        def do_HEAD(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path.startswith("/source/"):
                self._serve_source(unquote(parsed.path[len("/source/"):]), head_only=True)
                return
            self._static(True)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path not in {"/api/decision", "/api/duration", "/api/revision"}:
                self._json(404, {"ok": False, "error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length <= 0 or length > 32_768:
                self._json(400, {"ok": False, "error": "invalid request size"})
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if parsed.path == "/api/decision":
                    state = record_decision(
                        project_dir,
                        decision=str(body.get("decision") or ""),
                        reviewer=str(body.get("reviewer") or ""),
                        note=str(body.get("note") or ""),
                    )
                    self._json(200, {"ok": True, "state": state})
                    return
                if parsed.path == "/api/revision":
                    from .revisions import record_revision_request

                    auto_recut = bool(body.get("auto_recut", False))
                    duration_request = None
                    reviewer = str(body.get("reviewer") or "").strip()
                    note = str(body.get("note") or "").strip()
                    if auto_recut:
                        mode = str(body.get("mode") or "at_most")
                        if mode not in {"unlimited", "at_most", "exact"}:
                            raise ActionCutError("时长模式无效。")
                        target_seconds = None
                        if mode != "unlimited":
                            try:
                                target_seconds = float(body.get("target_seconds"))
                            except (TypeError, ValueError):
                                raise ActionCutError("目标时长必须是数字秒数。")
                            if not (0.1 <= target_seconds <= 24 * 3600):
                                raise ActionCutError("目标时长需在 0.1 秒到 24 小时之间。")
                        try:
                            max_speed = float(body.get("max_speed") or 10.0)
                        except (TypeError, ValueError):
                            raise ActionCutError("最高倍速必须是数字。")
                        if not (1.01 <= max_speed <= 20):
                            raise ActionCutError("最高倍速需在 1.01× 到 20× 之间。")
                        duration_request = {
                            "mode": mode,
                            "target_seconds": target_seconds,
                            "allow_speedup": bool(body.get("allow_speedup", False)),
                            "max_speed": max_speed,
                            "allow_drop_ordinary": bool(body.get("allow_drop_ordinary", False)),
                        }
                        if not reviewer:
                            reviewer = "时长控制"
                        if not note:
                            if mode == "unlimited":
                                note = "取消目标时长限制，按动作规则自动重剪。"
                            else:
                                note = f"自动重剪：目标时长{'精确' if mode == 'exact' else '不超过'} {target_seconds:g}s" + ("；允许提高普通动作倍速" if duration_request["allow_speedup"] else "") + ("；允许舍弃低重要性普通动作" if duration_request["allow_drop_ordinary"] else "")
                    state = record_revision_request(
                        project_dir,
                        reviewer=reviewer,
                        note=note,
                        auto_recut=auto_recut,
                        duration_request=duration_request,
                    )
                    self._json(200, {"ok": True, "revision": state, "message": "修改中：修改需求已提交，等待剪映剪辑工作流处理。"})
                    return
                if duration_state["running"]:
                    self._json(409, {"ok": False, "error": "已有时长调整正在生成新预览，请等待完成。"})
                    return
                duration_state.update(
                    {"running": True, "message": "正在按新时长重算规则并渲染预览，可能需要数分钟（取决于片长）…", "error": None, "result": None, "started_at": now_iso(), "finished_at": None}
                )

                def worker() -> None:
                    try:
                        result = apply_duration_change(project_dir, body)
                        if result.get("ok"):
                            duration_state["result"] = result
                            duration_state["message"] = result.get("message", "新预览已生成")
                        else:
                            duration_state["error"] = result.get("error") or "无法应用该目标时长。"
                            duration_state["message"] = "未生成新预览，当前预览保持不变。"
                    except Exception as exc:  # keep the server alive and report to the UI
                        duration_state["error"] = f"时长调整失败：{exc}"
                        duration_state["message"] = "未生成新预览，当前预览保持不变。"
                    finally:
                        duration_state["running"] = False
                        duration_state["finished_at"] = now_iso()

                threading.Thread(target=worker, name="actioncut-duration", daemon=True).start()
                self._json(200, {"ok": True, "message": duration_state["message"], "state": duration_state})
                return
            except (UnicodeDecodeError, json.JSONDecodeError, ActionCutError) as exc:
                self._json(409 if isinstance(exc, ActionCutError) else 400, {"ok": False, "error": str(exc)})
                return

    server = ThreadingHTTPServer((host, int(port)), Handler)
    actual_port = server.server_address[1]
    print(f"ActionCut review: http://{host}:{actual_port}/", flush=True)
    print(f"项目：{project_dir}", flush=True)
    print("仅在当前电脑可访问；按 Ctrl+C 或终止任务即可停止。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
