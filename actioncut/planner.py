from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any

from .scan import load_index
from .util import ActionCutError, finite_number, now_iso, read_json, timecode, write_json, write_text


ROLES = ("important", "ordinary", "redundant", "context")
ROLE_LABELS = {"important": "重要动作", "ordinary": "普通动作", "redundant": "冗余 / 多余动作", "context": "语境素材"}

DEFAULT_POLICY: dict[str, dict[str, Any]] = {
    "important": {"action": "keep", "speed": 1.0},
    "ordinary": {"action": "speed", "speed": 1.5, "adjustable": True, "min_speed": 1.0, "max_speed": 2.0},
    "redundant": {"action": "drop"},
    "context": {"action": "drop"},
}


def _default_role(importance: int) -> str:
    if importance >= 4:
        return "important"
    if importance >= 2:
        return "ordinary"
    return "redundant"


def validate_events(events_data: Any, index: dict[str, Any]) -> list[dict[str, Any]]:
    entries = events_data.get("events") if isinstance(events_data, dict) else events_data
    if not isinstance(entries, list):
        raise ActionCutError("events.json 顶层应为列表，或含 events 列表的对象。")
    videos = {v["video_id"]: v for v in index.get("videos", [])}
    errors: list[str] = []
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for number, raw in enumerate(entries, start=1):
        prefix = f"events[{number}]"
        if not isinstance(raw, dict):
            errors.append(f"{prefix}: 必须是对象")
            continue
        eid = str(raw.get("id") or "").strip()
        if not eid:
            errors.append(f"{prefix}: 缺少 id")
            continue
        if eid in seen:
            errors.append(f"{prefix}: id 重复：{eid}")
            continue
        seen.add(eid)
        sid = raw.get("source_id")
        if sid not in videos:
            errors.append(f"{eid}: source_id={sid!r} 不在 source_index.json 中")
            continue
        duration = float(videos[sid]["duration"])
        try:
            start = finite_number(raw.get("start"), f"{eid}.start")
            end = finite_number(raw.get("end"), f"{eid}.end")
        except ActionCutError as exc:
            errors.append(str(exc))
            continue
        if start < 0 or end <= start:
            errors.append(f"{eid}: 需要 0 ≤ start < end，收到 {start}–{end}")
            continue
        if end > duration + 0.05:
            errors.append(f"{eid}: end={end} 超出 {sid} 时长 {duration}")
            continue
        end = min(end, duration)
        try:
            importance = int(raw.get("importance"))
        except (TypeError, ValueError):
            errors.append(f"{eid}: importance 必须是 1–5 的整数")
            continue
        if not 1 <= importance <= 5:
            errors.append(f"{eid}: importance 必须在 1–5 之间")
            continue
        role = raw.get("role") or _default_role(importance)
        if role not in ROLES:
            errors.append(f"{eid}: role={role!r}，允许 {', '.join(ROLES)}")
            continue
        description = str(raw.get("description") or "").strip()
        if not description:
            errors.append(f"{eid}: description 不能为空（写清实际发生的事件/动作）")
            continue
        flags = raw.get("flags") or []
        if not isinstance(flags, list):
            errors.append(f"{eid}: flags 必须是列表")
            continue
        focus = raw.get("focus") or {"x": 0.5, "y": 0.5}
        try:
            fx = min(1.0, max(0.0, finite_number(focus.get("x", 0.5), f"{eid}.focus.x")))
            fy = min(1.0, max(0.0, finite_number(focus.get("y", 0.5), f"{eid}.focus.y")))
        except AttributeError:
            errors.append(f"{eid}: focus 必须是 {{'x': 0–1, 'y': 0–1}}")
            continue
        event_framing = raw.get("framing")
        if event_framing is not None and event_framing not in {"crop", "blur_pad"}:
            errors.append(f"{eid}: framing 只能是 crop、blur_pad 或省略")
            continue
        hint_speed = raw.get("suggested_speed")
        if hint_speed is not None:
            try:
                hint_speed = finite_number(hint_speed, f"{eid}.suggested_speed")
                if hint_speed <= 0:
                    errors.append(f"{eid}: suggested_speed 必须大于 0")
                    continue
            except ActionCutError as exc:
                errors.append(str(exc))
                continue
        score = raw.get("confidence")
        if score is not None:
            try:
                score = min(1.0, max(0.0, float(score)))
            except (TypeError, ValueError):
                errors.append(f"{eid}: confidence 必须是 0–1")
                continue
        normalized.append(
            {
                **raw,
                "id": eid,
                "source_id": sid,
                "start": round(start, 6),
                "end": round(end, 6),
                "importance": importance,
                "role": role,
                "description": description,
                "flags": [str(x) for x in flags],
                "focus": {"x": round(fx, 4), "y": round(fy, 4)},
                "framing": event_framing,
                "suggested_speed": round(hint_speed, 4) if hint_speed is not None else None,
                "confidence": score,
            }
        )
    if errors:
        raise ActionCutError("events.json 校验失败：\n- " + "\n- ".join(errors[:60]))
    # Annotation windows should not double-count footage.  Tiny 1 ms roundoff
    # is tolerated; real overlap is a bookkeeping error the editor must see.
    by_source: dict[str, list[dict[str, Any]]] = {}
    for event in normalized:
        by_source.setdefault(event["source_id"], []).append(event)
    for sid, events in by_source.items():
        events.sort(key=lambda e: (e["start"], e["end"]))
        for left, right in zip(events, events[1:]):
            if right["start"] < left["end"] - 0.001:
                raise ActionCutError(
                    f"events.json 校验失败：{sid} 中 {left['id']} ({left['start']}–{left['end']}) 与 "
                    f"{right['id']} ({right['start']}–{right['end']}) 重叠。请将动作边界拆清，避免重复剪入。"
                )
    return normalized


def coverage_audit(events: list[dict[str, Any]], index: dict[str, Any]) -> dict[str, Any]:
    """Report source-clock gaps so an annotator can catch unexamined footage."""
    result: dict[str, Any] = {"videos": [], "total_duration": 0.0, "covered_seconds": 0.0, "gaps": []}
    for video in index.get("videos", []):
        sid, duration = video["video_id"], float(video["duration"])
        own = sorted((e for e in events if e["source_id"] == sid), key=lambda e: e["start"])
        cursor = 0.0
        covered = 0.0
        gaps: list[dict[str, Any]] = []
        for event in own:
            if event["start"] - cursor > 0.05:
                gaps.append({"source_id": sid, "start": round(cursor, 3), "end": round(event["start"], 3)})
            cursor = max(cursor, event["end"])
            covered += max(0.0, event["end"] - event["start"])
        if duration - cursor > 0.05:
            gaps.append({"source_id": sid, "start": round(cursor, 3), "end": round(duration, 3)})
        result["videos"].append(
            {
                "source_id": sid,
                "duration": round(duration, 3),
                "covered_seconds": round(covered, 3),
                "coverage_ratio": round(covered / duration, 4) if duration else 1.0,
                "gaps": gaps,
            }
        )
        result["total_duration"] += duration
        result["covered_seconds"] += covered
        result["gaps"].extend(gaps)
    result["total_duration"] = round(result["total_duration"], 3)
    result["covered_seconds"] = round(result["covered_seconds"], 3)
    result["coverage_ratio"] = round(result["covered_seconds"] / result["total_duration"], 4) if result["total_duration"] else 1.0
    return result


def _policy_from_brief(brief: dict[str, Any]) -> dict[str, dict[str, Any]]:
    policy = copy.deepcopy(DEFAULT_POLICY)
    raw = brief.get("policy") or {}
    if not isinstance(raw, dict):
        raise ActionCutError("brief.policy 必须是对象。")
    for role in ROLES:
        if role not in raw:
            continue
        override = raw[role]
        if not isinstance(override, dict):
            raise ActionCutError(f"brief.policy.{role} 必须是对象。")
        policy[role].update(override)
    for role, entry in policy.items():
        action = entry.get("action")
        if action not in {"keep", "speed", "drop"}:
            raise ActionCutError(f"brief.policy.{role}.action 必须是 keep / speed / drop。")
        if action != "drop":
            for key in ("speed", "min_speed", "max_speed"):
                if key in entry:
                    entry[key] = finite_number(entry[key], f"policy.{role}.{key}")
                    if entry[key] <= 0:
                        raise ActionCutError(f"policy.{role}.{key} 必须大于 0")
            if entry.get("min_speed", 0) > entry.get("max_speed", entry.get("speed", 1.0)):
                raise ActionCutError(f"policy.{role}: min_speed 不能大于 max_speed。")
    speed_range = brief.get("speed_range", [1.0, 2.0])
    if not isinstance(speed_range, list) or len(speed_range) != 2:
        raise ActionCutError("brief.speed_range 应为 [最小值, 最大值]。")
    low, high = finite_number(speed_range[0], "speed_range[0]"), finite_number(speed_range[1], "speed_range[1]")
    if not (0 < low <= high):
        raise ActionCutError("brief.speed_range 必须满足 0 < 最小值 ≤ 最大值。")
    return policy


def _role_speed(role: str, policy: dict[str, dict[str, Any]], event: dict[str, Any], speed_range: tuple[float, float]) -> tuple[float, float, float]:
    config = policy[role]
    action = config["action"]
    base = float(config.get("speed", 1.0))
    if role == "important":
        base = float(config.get("speed", 1.0))
    hint = event.get("suggested_speed")
    min_speed = float(config.get("min_speed", base))
    max_speed = float(config.get("max_speed", base))
    if action == "speed" and hint is not None:
        base = hint
    if action in {"keep", "speed"} and role != "important":
        base = min(speed_range[1], max(speed_range[0], base))
        min_speed = max(speed_range[0], min(min_speed, base))
        max_speed = min(speed_range[1], max(max_speed, base))
    if role == "important":
        min_speed = max_speed = base
    return base, min_speed, max_speed


def compile_edl(project_dir: Path, brief: dict[str, Any], events_data: dict[str, Any] | list[Any]) -> tuple[dict[str, Any], str]:
    project_dir = Path(project_dir).resolve()
    index = load_index(project_dir)
    events = validate_events(events_data, index)
    coverage = coverage_audit(events, index)
    order = {v["video_id"]: i for i, v in enumerate(index["videos"])}
    videos = {v["video_id"]: v for v in index["videos"]}
    policy = _policy_from_brief(brief)
    speed_range_raw = brief.get("speed_range", [1.0, 2.0])
    speed_range = (float(speed_range_raw[0]), float(speed_range_raw[1]))
    keep_audio = bool(brief.get("keep_original_audio", True))
    crop_mode = brief.get("framing", "crop")
    if crop_mode not in {"crop", "blur_pad"}:
        raise ActionCutError("brief.framing 只支持 crop（焦点裁切）或 blur_pad（模糊衬底）。")

    candidates: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for event in events:
        role = event["role"]
        cfg = policy[role]
        action = cfg["action"]
        if action == "drop":
            dropped.append(
                {
                    "event_id": event["id"],
                    "source_id": event["source_id"],
                    "source_in": event["start"],
                    "source_out": event["end"],
                    "role": role,
                    "importance": event["importance"],
                    "description": event["description"],
                    "reason": "冗余 / 非叙事所需动作，按规则删除" if role == "redundant" else "非必要语境素材，按规则删除",
                }
            )
            continue
        base, min_speed, max_speed = _role_speed(role, policy, event, speed_range)
        if role == "important" and abs(base - 1.0) > 1e-9 and not bool(cfg.get("allow_slow_motion", False)):
            # Do not silently slow a key action to fill a duration.
            base = 1.0
            min_speed = max_speed = 1.0
        adjustable = bool(cfg.get("adjustable", action == "speed")) and role != "important"
        candidates.append(
            {
                "event_id": event["id"],
                "source_id": event["source_id"],
                "source_in": event["start"],
                "source_out": event["end"],
                "source_duration": round(event["end"] - event["start"], 6),
                "role": role,
                "importance": event["importance"],
                "description": event["description"],
                "flags": event["flags"],
                "focus": event["focus"],
                "framing": event.get("framing"),
                "base_speed": base,
                "speed": base,
                "min_speed": min_speed,
                "max_speed": max_speed,
                "adjustable": adjustable,
            }
        )

    candidates.sort(key=lambda c: (order.get(c["source_id"], 10**9), c["source_in"]))

    def raw_total(items: list[dict[str, Any]]) -> float:
        return sum(item["source_duration"] / item["speed"] for item in items)

    warnings: list[str] = []
    if coverage["gaps"]:
        gap_text = "、".join(f"{g['source_id']} {g['start']}–{g['end']}s" for g in coverage["gaps"][:6])
        warnings.append(f"事件标注没有覆盖全部源时间：{gap_text}。请核对是否遗漏动作或等待区间；未标注区间不会进入 EDL。")
    target_value = brief.get("target_duration")
    target: float | None = None
    tolerance = 0.05
    target_mode = brief.get("target_mode", "at_most")
    if target_value not in (None, "", 0, 0.0):
        target = finite_number(target_value, "brief.target_duration")
        if target <= 0:
            raise ActionCutError("brief.target_duration 必须大于 0，或设为 null 表示不限制时长。")
        tolerance = finite_number(brief.get("target_tolerance", 0.1), "brief.target_tolerance")
        if tolerance < 0:
            raise ActionCutError("brief.target_tolerance 不能为负。")
    if target_mode not in {"at_most", "exact"}:
        raise ActionCutError("brief.target_mode 只支持 at_most 或 exact。")

    initial_total = raw_total(candidates)
    fitted_speeds = False
    if target is not None and candidates and initial_total > target + tolerance:
        adjustable = [c for c in candidates if c["adjustable"] and c["max_speed"] > c["base_speed"] + 1e-9]

        def apply_factor(factor: float) -> None:
            for item in adjustable:
                item["speed"] = min(item["max_speed"], item["base_speed"] * factor)

        max_factor = max([item["max_speed"] / item["base_speed"] for item in adjustable], default=1.0)
        apply_factor(max_factor)
        if raw_total(candidates) <= target + tolerance:
            low_factor, high_factor = 1.0, max_factor
            for _ in range(48):
                mid = (low_factor + high_factor) / 2.0
                apply_factor(mid)
                if raw_total(candidates) > target:
                    low_factor = mid
                else:
                    high_factor = mid
            apply_factor(high_factor)
            fitted_speeds = True
        if raw_total(candidates) > target + tolerance and brief.get("allow_drop_ordinary", False):
            # Last-resort policy explicitly delegated by the brief: remove the
            # least important ordinary events, never important actions.
            while raw_total(candidates) > target + tolerance:
                optional = [c for c in candidates if c["role"] == "ordinary"]
                if not optional:
                    break
                victim = min(optional, key=lambda c: (c["importance"], c["source_in"]))
                candidates.remove(victim)
                dropped.append(
                    {
                        "event_id": victim["event_id"],
                        "source_id": victim["source_id"],
                        "source_in": victim["source_in"],
                        "source_out": victim["source_out"],
                        "role": victim["role"],
                        "importance": victim["importance"],
                        "description": victim["description"],
                        "reason": "为满足目标时长上限，按 brief.allow_drop_ordinary 舍弃低优先级普通动作",
                    }
                )
        for item in candidates:
            item["speed"] = round(item["speed"], 4)
    elif candidates:
        for item in candidates:
            item["speed"] = round(item["speed"], 4)

    total_after_fit = raw_total(candidates)
    target_check: dict[str, Any] = {"target_duration": target, "target_mode": target_mode, "tolerance": tolerance}
    if target is None:
        target_check.update({"status": "unlimited", "feasible": True})
    elif total_after_fit > target + tolerance:
        warnings.append(
            f"目标时长 {target:.3f}s 无法在“保留全部重要/普通动作、限制最高倍速”的规则下达到："
            f"当前最短约 {total_after_fit:.3f}s。请放宽时长上限、倍速上限，或明确允许舍弃低优先级普通动作。"
        )
        target_check.update({"status": "over_target", "feasible": False, "shortest_under_policy": round(total_after_fit, 3)})
    elif total_after_fit < target - tolerance and target_mode == "exact":
        warnings.append(
            f"精确目标 {target:.3f}s 下，按当前规则只能得到 {total_after_fit:.3f}s。"
            "ActionCut 不会用已删除的冗余素材凑时长，也不会擅自慢放重要动作；请增加可用素材或调整规则。"
        )
        target_check.update({"status": "under_target", "feasible": False})
    else:
        target_check.update({"status": "within_tolerance", "feasible": True})

    segments: list[dict[str, Any]] = []
    timeline_cursor = 0.0
    for count, item in enumerate(candidates, start=1):
        speed = item["speed"]
        src_dur = round(item["source_out"] - item["source_in"], 6)
        target_dur = round(src_dur / speed, 6)
        timeline_in = round(timeline_cursor, 6)
        timeline_out = round(timeline_in + target_dur, 6)
        timeline_cursor = timeline_out
        role = item["role"]
        if role == "important":
            reason = f"重要动作，原速 ×{speed:g} 保留"
        elif speed > 1.0:
            reason = f"普通动作，加速 ×{speed:g}，保留动作过程"
        else:
            reason = f"{ROLE_LABELS[role]}，×{speed:g} 保留"
        if fitted_speeds and item["adjustable"] and speed > item["base_speed"] + 1e-6:
            reason += "（为满足目标时长在规则上限内自动提速）"
        source = videos[item["source_id"]]
        segments.append(
            {
                "id": f"S{count:03d}",
                "event_ids": [item["event_id"]],
                "source_id": item["source_id"],
                "source_rel": source["relative_path"],
                "source_in": round(item["source_in"], 6),
                "source_out": round(item["source_out"], 6),
                "source_duration": src_dur,
                "speed": speed,
                "timeline_in": timeline_in,
                "timeline_out": timeline_out,
                "timeline_duration": target_dur,
                "role": role,
                "importance": item["importance"],
                "description": item["description"],
                "framing": {"mode": item.get("framing") or crop_mode, "focus_x": item["focus"]["x"], "focus_y": item["focus"]["y"]},
                "reason": reason,
            }
        )

    dropped.sort(key=lambda d: (order.get(d["source_id"], 10**9), d["source_in"]))
    total_source = float(index.get("total_duration", sum(v["duration"] for v in index["videos"])))
    output_duration = round(timeline_cursor, 6)
    kept_source_duration = round(sum(s["source_duration"] for s in segments), 6)
    summary = {
        "source_videos": len(index["videos"]),
        "source_duration": round(total_source, 3),
        "event_coverage_ratio": coverage["coverage_ratio"],
        "unannotated_gaps": coverage["gaps"],
        "annotated_events": len(events),
        "kept_segments": len(segments),
        "important_kept": sum(1 for s in segments if s["role"] == "important"),
        "ordinary_kept": sum(1 for s in segments if s["role"] == "ordinary"),
        "context_kept": sum(1 for s in segments if s["role"] == "context"),
        "events_removed": len(dropped),
        "redundant_removed": sum(1 for d in dropped if d["role"] == "redundant"),
        "removed_event_seconds": round(sum(d["source_out"] - d["source_in"] for d in dropped), 3),
        "kept_source_seconds": kept_source_duration,
        "output_duration": output_duration,
        "overall_time_ratio": round(output_duration / total_source, 4) if total_source else None,
        "average_speed_on_kept": round(kept_source_duration / output_duration, 4) if output_duration else None,
        "target_check": target_check,
    }
    output_config: dict[str, Any] = {
        "width": 1080,
        "height": 1920,
        "aspect_ratio": "9:16",
        "fps": 30,
        "video_codec": "h264",
        "video_bitrate_kbps": 6000,
        "audio_codec": "aac",
        "audio_bitrate_kbps": 192,
        "container": "mp4",
        "pixel_format": "yuv420p",
        "keep_audio": keep_audio,
    }
    for key in ("audio_fade_in_seconds", "audio_fade_out_seconds"):
        if brief.get(key) is not None:
            fade_value = finite_number(brief[key], f"brief.{key}")
            if fade_value < 0:
                raise ActionCutError(f"brief.{key} 不能为负。")
            if fade_value > 0:
                output_config[key] = round(fade_value, 3)
    edl = {
        "schema_version": 1,
        "generator": "ActionCut 0.1.0-beta.2",
        "project": read_json(project_dir / "project.json"),
        "created_at": now_iso(),
        "title": brief.get("title") or read_json(project_dir / "project.json").get("name", "ActionCut"),
        "brief_snapshot": copy.deepcopy(brief),
        "output": output_config,
        "summary": summary,
        "warnings": warnings,
        "segments": segments,
        "dropped": dropped,
    }
    return edl, decision_markdown(edl, events, videos)


def decision_markdown(edl: dict[str, Any], events: list[dict[str, Any]], videos: dict[str, dict[str, Any]]) -> str:
    summary = edl["summary"]
    policy = edl["brief_snapshot"].get("policy", {})
    lines = [
        f"# ActionCut 剪辑决策报告 · {edl['title']}",
        "",
        f"- 生成时间：{edl['created_at']}",
        f"- 素材：{summary['source_videos']} 条视频，共 {summary['source_duration']:.3f}s",
        f"- 事件：标注 {summary['annotated_events']} 个；剪入 {summary['kept_segments']} 段；删除 {summary['events_removed']} 个冗余/非必要事件",
        f"- 成片预览时长：**{summary['output_duration']:.3f}s**（剪入素材原长 {summary['kept_source_seconds']:.3f}s，平均倍速 {summary['average_speed_on_kept'] or 1:.2f}×）",
        f"- 时长目标：{summary['target_check']}",
        "",
        "> 原则：重要动作原速保留；普通动作按规则加速但保留完整动作过程；冗余/无信息动作直接从时间线移除。",
        "",
    ]
    if edl.get("warnings"):
        lines += ["## 需要留意", ""] + [f"- ⚠️ {w}" for w in edl["warnings"]] + [""]
    lines += [
        "## 逐事件决策",
        "",
        "| 事件 | 素材 / 源区间 | 观察到的事件或动作 | 角色 / 重要度 | 成片区间 | 决策 |",
        "|---|---|---|---|---|---|",
    ]
    event_by_id = {e["id"]: e for e in events}
    seg_by_event = {eid: s for s in edl["segments"] for eid in s["event_ids"]}
    drop_by_event = {d["event_id"]: d for d in edl["dropped"]}
    ordered = sorted(events, key=lambda e: (e["source_id"], e["start"], e["id"]))
    for event in ordered:
        eid = event["id"]
        video = videos[event["source_id"]]
        source_label = f"{event['source_id']} `{video['filename']}`<br>{timecode(event['start'])} – {timecode(event['end'])}"
        role_label = f"{ROLE_LABELS[event['role']]} / {event['importance']}"
        desc = event["description"].replace("|", "\\|").replace("\n", " ")
        if eid in seg_by_event:
            seg = seg_by_event[eid]
            out_label = f"{timecode(seg['timeline_in'])} – {timecode(seg['timeline_out'])}"
            decision = f"剪入 {seg['id']} · ×{seg['speed']:g} · {seg['reason']}"
        else:
            d = drop_by_event.get(eid)
            out_label = "—"
            decision = f"删除 · {d['reason'] if d else '按规则移除'}"
        lines.append(f"| {eid} | {source_label} | {desc} | {role_label} | {out_label} | {decision} |")
    lines += [
        "",
        "## 最终封装规格（审核通过后才执行）",
        "",
        "- 容器：MP4；画面：H.264 / yuv420p；画布：1080×1920（9:16 竖屏）；帧率：30fps CFR",
        "- 视频码流：6000 kb/s；音频：AAC 192 kb/s / 48kHz 双声道；faststart",
        "- 预览仅用于检阅节奏与取舍，分辨率低于最终成片；最终导出会校验分辨率、比例、帧率、实际码率与时长。",
        "",
    ]
    return "\n".join(lines)


def write_plan(project_dir: Path, brief: dict[str, Any], events_data: Any) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    edl, markdown = compile_edl(project_dir, brief, events_data)
    plan_dir = project_dir / "plan"
    write_json(plan_dir / "edl.json", edl)
    write_json(plan_dir / "brief_used.json", brief)
    events_list = events_data.get("events", []) if isinstance(events_data, dict) else events_data
    write_json(plan_dir / "events_used.json", {"events": events_list})
    write_text(plan_dir / "decision_report.md", markdown)
    return edl
