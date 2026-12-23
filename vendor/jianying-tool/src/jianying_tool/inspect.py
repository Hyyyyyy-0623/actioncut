from __future__ import annotations

import json
import string
from dataclasses import asdict, dataclass
from pathlib import Path

from .native_codec import DraftDecodeError, decode_file, project_content_path
from .paths import resolve_material_path
from .audio_effects import describe_audio_effect


@dataclass(frozen=True)
class DraftSummary:
    name: str
    path: str
    content_file: str | None
    content_bytes: int | None
    has_backup: bool
    has_timelines: bool


def list_drafts(root: Path) -> list[DraftSummary]:
    if not root.exists():
        return []
    result: list[DraftSummary] = []
    for path in sorted(root.iterdir(), key=lambda item: item.name.lower()):
        if not path.is_dir() or path.name.startswith("."):
            continue
        content = project_content_path(path)
        result.append(
            DraftSummary(
                name=path.name,
                path=str(path),
                content_file=str(content) if content.is_file() else None,
                content_bytes=content.stat().st_size if content.is_file() else None,
                has_backup=(path / f"{content.name}.bak").is_file(),
                has_timelines=(path / "Timelines").is_dir(),
            )
        )
    return result


def _finalise_store_report(report: dict) -> None:
    """Fill in the derived fields, so every way out of the check has them.

    These used to be filled in at the end of the happy path only, which left a
    caller reading report["errors"] with a KeyError whenever the index itself
    was the problem — exactly when it most wants to know.
    """
    counts: dict[str, int] = {}
    for problem in report["problems"]:
        counts[problem["kind"]] = counts.get(problem["kind"], 0) + 1
    report["counts"] = counts
    report["errors"] = sum(1 for p in report["problems"] if p["severity"] == "error")
    report["warnings"] = sum(1 for p in report["problems"] if p["severity"] == "warning")


def _compare_store_to_disk(root: Path, on_disk: list[str], entries: list[dict],
                           report: dict) -> None:
    """Record every way the index and the folders disagree.

    The categories are meant to partition: an entry is dangling, or has no
    content, or is healthy but lives under another root, or is fine. Letting a
    dangling entry also count as "another root" made the tallies overlap and
    read as more problems than there were.
    """
    problems = report["problems"]
    by_name: dict[str, list[dict]] = {}
    registered: set[str] = set()
    reachable = 0
    root_key = str(root).replace("\\", "/").rstrip("/")

    for entry in entries:
        name = str(entry.get("draft_name") or "")
        raw = str(entry.get("draft_fold_path") or "").replace("\\", "/")
        folder = Path(raw) if raw else None
        by_name.setdefault(name, []).append(entry)

        if folder is not None:
            registered.add(folder.name)
            if project_content_path(folder).is_file():
                reachable += 1

        if folder is None or not folder.is_dir():
            problems.append({
                "kind": "dangling", "severity": "error", "name": name,
                "detail": f"{name!r} is registered but {raw or '(no path)'} does not "
                          f"exist — creating a draft with this name again reads as "
                          f"a corrupted draft",
            })
            continue

        if not project_content_path(folder).is_file():
            problems.append({
                "kind": "missing_content", "severity": "error", "name": name,
                "detail": f"{name!r} has a folder at {raw} but no draft timeline file",
            })

        entry_root = str(entry.get("draft_root_path") or "").replace("\\", "/").rstrip("/")
        if entry_root and entry_root != root_key:
            problems.append({
                "kind": "other_root", "severity": "warning", "name": name,
                "detail": f"{name!r} is a working draft, but under a different root: "
                          f"{entry_root} — it will not show up in a listing of this one",
            })

    for name, group in sorted(by_name.items()):
        if len(group) > 1:
            where = ", ".join(sorted(str(e.get("draft_fold_path") or "?") for e in group))
            problems.append({
                "kind": "duplicate_name", "severity": "error", "name": name,
                "detail": f"{name!r} appears {len(group)} times in the index, so a "
                          f"lookup by name is ambiguous: {where}",
            })

    for name in on_disk:
        if name not in registered:
            problems.append({
                "kind": "unregistered", "severity": "warning", "name": name,
                "detail": f"{name!r} is a folder in this root with no index entry; "
                          f"Jianying does not reliably show a draft it has not scanned",
            })

    report["reachable"] = reachable


def check_draft_store(root: Path) -> dict:
    """Compare Jianying's draft index against the folders that are actually there.

    The two are maintained by different parties. The library writes draft
    folders straight to disk and never touches the index; Jianying owns the
    index and registers what it finds. Nothing reconciles them, so they drift —
    and the drift is not cosmetic.

    A draft's identity is its ``draft_id``, but Jianying resolves one by *name*
    through the index. An entry whose folder is gone therefore shadows a later
    draft created under the same name: the lookup lands on the dead entry,
    whose ``draft_content.json`` is missing, and the app reports the draft as
    corrupted. Deleting the draft is not what causes it — deleting the folder
    while leaving the entry is, and the documented way to delete one ("close
    Jianying, remove the folder") does exactly that every time.

    Read-only, so it runs with Jianying open. Reporting is the point: repairing
    the index while the app holds it in memory does not stick.
    """
    index_path = root / "root_meta_info.json"
    report: dict = {
        "root": str(root),
        "index_file": str(index_path),
        "index_readable": False,
        "indexed": 0,
        "reachable": 0,
        "on_disk": 0,
        "problems": [],
    }

    on_disk = sorted(p.name for p in root.iterdir()
                     if p.is_dir() and not p.name.startswith(".")) if root.is_dir() else []
    report["on_disk"] = len(on_disk)

    def read_entries() -> list[dict] | None:
        """The index's entries, or None with the reason already recorded."""
        if not index_path.is_file():
            # Not an error: a root Jianying has never registered anything in.
            report["problems"].append({
                "kind": "no_index", "severity": "warning", "name": None,
                "detail": f"{index_path.name} is absent, so nothing here is registered "
                          f"with Jianying; {len(on_disk)} folder(s) on disk",
            })
            return None
        try:
            data = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            report["problems"].append({
                "kind": "unreadable_index", "severity": "error", "name": None,
                "detail": f"cannot read {index_path.name}: {exc}",
            })
            return None
        report["index_readable"] = True
        return data.get("all_draft_store") or []

    found = read_entries()
    if found is not None:
        report["indexed"] = len(found)
        _compare_store_to_disk(root, on_disk, found, report)

    _finalise_store_report(report)
    return report


def list_text_decorations(root: Path, query: str = "", limit: int = 100) -> list[dict]:
    """List text bubbles/effects discovered in readable local drafts."""
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    if not isinstance(query, str):
        raise ValueError("query must be text")
    found: dict[tuple[str, str, str], dict] = {}
    for summary in list_drafts(root):
        if not summary.content_file:
            continue
        try:
            data, _ = decode_file(Path(summary.content_file), install_dir=None)
        except DraftDecodeError:
            continue
        for item in (data.get("materials", {}).get("effects") or []):
            if not isinstance(item, dict) or item.get("type") not in {"text_shape", "text_effect"}:
                continue
            name = str(item.get("name") or "")
            effect_id = str(item.get("effect_id") or "")
            resource_id = str(item.get("resource_id") or effect_id)
            haystack = f"{name} {effect_id} {resource_id}".casefold()
            if query.casefold() not in haystack:
                continue
            key = (effect_id, resource_id, item.get("type", ""))
            entry = found.setdefault(key, {
                "kind": "bubble" if item.get("type") == "text_shape" else "effect",
                "name": name or None,
                "effect_id": effect_id,
                "resource_id": resource_id,
                "path": item.get("path"),
                "drafts": [],
            })
            if summary.name not in entry["drafts"]:
                entry["drafts"].append(summary.name)
    return list(found.values())[:limit]


def inspect_draft(path: Path) -> dict:
    content = project_content_path(path)
    if not content.is_file():
        raise FileNotFoundError(f"draft content file not found: {content}")
    raw = content.read_bytes()
    try:
        data, format_name = decode_file(content, install_dir=None)
    except DraftDecodeError:
        alphabet = set(string.ascii_letters + string.digits + "+/=\r\n")
        printable_ratio = sum(byte in bytes(string.printable, "ascii") for byte in raw[:4096]) / max(
            1, min(len(raw), 4096)
        )
        base64_like = printable_ratio > 0.98 and all(chr(byte) in alphabet for byte in raw[:4096])
        layout = _read_layout(path / "timeline_layout.json")
        return {
            "name": path.name,
            "path": str(path),
            "content_bytes": len(raw),
            "readable": False,
            "format": "encoded-or-encrypted" if base64_like else "unknown-binary",
            "codec_error": "native decoder unavailable or rejected this payload",
            "top_level_keys": [],
            "track_count": None,
            "track_types": [],
            "timeline_layout": layout,
        }
    tracks = data.get("tracks", []) if isinstance(data, dict) else []
    resources_by_id = {
        item.get("id"): item
        for category in ("effects", "video_effects", "audio_effects", "material_animations", "masks", "common_masks", "common_mask", "chromas", "canvases")
        for item in (data.get("materials", {}).get(category) or [])
    }
    video_materials_by_id = {
        item.get("id"): item for item in (data.get("materials", {}).get("videos") or [])
        if isinstance(item, dict)
    }
    media_by_id = dict(video_materials_by_id)
    media_by_id.update({item.get("id"): item for item in data.get("materials", {}).get("audios", []) or []
                        if isinstance(item, dict)})
    text_materials_by_id = {
        item.get("id"): item for item in (data.get("materials", {}).get("texts") or [])
        if isinstance(item, dict)
    }
    def text_value(material_id: str | None) -> str | None:
        material = text_materials_by_id.get(material_id)
        if not material:
            return None
        try:
            body = json.loads(material.get("content", "{}"))
        except (TypeError, json.JSONDecodeError):
            return None
        return body.get("text") if isinstance(body, dict) else None
    def resource_name(item: dict) -> str | None:
        if item.get("name"):
            return item.get("name")
        animations = item.get("animations")
        if isinstance(animations, list) and animations:
            return animations[0].get("name")
        return None
    track_details = []
    for track in tracks if isinstance(tracks, list) else []:
        if not isinstance(track, dict):
            continue
        segments = track.get("segments", [])
        track_type = track.get("type")
        detail_segments = []
        for index, segment in enumerate(segments if isinstance(segments, list) else []):
            if not isinstance(segment, dict):
                continue
            resource_refs = list(segment.get("extra_material_refs", []))
            speed_resource = next((item for item in (data.get("materials", {}).get("speeds", []) or [])
                                   if item.get("id") in resource_refs), None)
            # Dedicated filter/effect tracks use material_id as the segment's
            # resource reference instead of extra_material_refs.
            if track_type in {"filter", "effect"} and segment.get("material_id") in resources_by_id:
                if segment.get("material_id") not in resource_refs:
                    resource_refs.insert(0, segment.get("material_id"))
            detail_segments.append(
                {
                    "index": index,
                    "id": segment.get("id"),
                    "material_id": segment.get("material_id"),
                    "material_type": media_by_id.get(segment.get("material_id"), {}).get("type"),
                    "material_name": (media_by_id.get(segment.get("material_id"), {}).get("material_name")
                                      or media_by_id.get(segment.get("material_id"), {}).get("name")),
                    "material_path": media_by_id.get(segment.get("material_id"), {}).get("path"),
                    "target_timerange": segment.get("target_timerange"),
                    "source_timerange": segment.get("source_timerange"),
                    "speed": segment.get("speed", 1.0),
                    "speed_mode": speed_resource.get("mode", 0) if isinstance(speed_resource, dict) else 0,
                    "curve_speed": speed_resource.get("curve_speed") if isinstance(speed_resource, dict) else None,
                    "reverse": bool(segment.get("reverse", False)),
                    "visible": bool(segment.get("visible", True)),
                    "change_pitch": bool(segment.get("is_tone_modify", False)),
                    "volume": segment.get("volume", 1.0),
                    "has_transition": isinstance(segment.get("transition"), dict),
                    "clip": segment.get("clip"),
                    "uniform_scale": segment.get("uniform_scale"),
                    "crop": video_materials_by_id.get(segment.get("material_id"), {}).get("crop"),
                    "text": text_value(segment.get("material_id")),
                    "keyframes": [
                        {"property": item.get("property_type"),
                         "points": [{"time": point.get("time_offset", 0) / 1_000_000,
                                     "values": point.get("values")}
                                    for point in item.get("keyframe_list", [])]}
                        for item in segment.get("common_keyframes", [])
                    ],
                    "effects": [
                        {"material_id": ref, "type": resources_by_id[ref].get("type"),
                         "name": resource_name(resources_by_id[ref]), "value": resources_by_id[ref].get("value"),
                         **(describe_audio_effect(resources_by_id[ref])
                            if resources_by_id[ref].get("type") == "audio_effect" else {}),
                         **({"animations": [
                             {"kind": anim.get("type"), "name": anim.get("name"),
                              "start": anim.get("start", 0) / 1_000_000,
                              "duration": anim.get("duration", 0) / 1_000_000}
                             for anim in resources_by_id[ref]["animations"]
                         ]} if isinstance(resources_by_id[ref].get("animations"), list) else {})}
                        for ref in resource_refs if ref in resources_by_id
                    ],
                }
            )
        track_details.append({"name": track.get("name"), "type": track_type,
                              "muted": bool(track.get("attribute", 0)), "segments": detail_segments})
    return {
        "name": path.name,
        "path": str(path),
        "cover": {"path": str(path / "draft_cover.jpg"),
                  "exists": (path / "draft_cover.jpg").is_file()},
        "content_bytes": content.stat().st_size,
        "readable": True,
        "format": format_name,
        "codec_used": format_name == "jianying-native",
        "top_level_keys": sorted(data) if isinstance(data, dict) else [],
        "track_count": len(tracks) if isinstance(tracks, list) else None,
        "track_types": sorted(
            {str(item.get("type")) for item in tracks if isinstance(item, dict) and "type" in item}
        )
        if isinstance(tracks, list)
        else [],
        "tracks": track_details,
        "material_counts": {
            key: len(value) for key, value in data.get("materials", {}).items() if isinstance(value, list)
        },
        "timeline_layout": _read_layout(path / "timeline_layout.json"),
    }


def diagnose_draft(path: Path) -> dict:
    """Validate a draft without modifying it and report actionable issues."""
    content = project_content_path(path)
    result = {"name": path.name, "path": str(path), "readable": False,
              "format": None, "ok": False, "errors": [], "warnings": []}
    if not path.is_dir():
        # Distinct from a missing timeline file: this is almost always a
        # wrong draft root, and the two fixes are different.
        result["errors"].append(
            f"draft directory not found: {path}"
            " (check --root / JIANYING_DRAFT_ROOT)"
        )
        return result
    if not content.is_file():
        result["errors"].append(f"draft content file not found: {content}")
        return result
    try:
        data, format_name = decode_file(content, install_dir=None)
    except DraftDecodeError as exc:
        result["errors"].append(str(exc))
        return result
    result.update(readable=True, format=format_name)
    materials = data.get("materials") if isinstance(data.get("materials"), dict) else {}
    pools = {name: items for name, items in materials.items() if isinstance(items, list)}
    material_by_id: dict[str, tuple[str, dict]] = {}
    conflicting_ids: set[str] = set()
    seen_signatures: dict[str, str] = {}
    for pool, items in pools.items():
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            item_id = str(item["id"])
            signature = json.dumps(item, sort_keys=True, ensure_ascii=False)
            if item_id in material_by_id:
                # Jianying itself emits byte-identical duplicates (a single
                # video material repeated eight times, for example), and an
                # identical duplicate resolves to the same object either way.
                # Only genuinely different bodies under one id are a problem.
                if seen_signatures.get(item_id) != signature:
                    conflicting_ids.add(item_id)
            else:
                material_by_id[item_id] = (pool, item)
                seen_signatures[item_id] = signature
    if conflicting_ids:
        result["errors"].append(
            f"material id reused for different content: {', '.join(sorted(conflicting_ids))}"
        )
    tracks = data.get("tracks")
    if not isinstance(tracks, list):
        result["errors"].append("tracks must be an array")
        result["ok"] = not result["errors"]
        return result
    track_ids: set[str] = set()
    track_names: set[str] = set()
    segment_ids: set[str] = set()
    max_end = 0
    for track_index, track in enumerate(tracks):
        if not isinstance(track, dict):
            result["errors"].append(f"track {track_index} is not an object")
            continue
        track_id = str(track.get("id", ""))
        if track_id and track_id in track_ids:
            result["errors"].append(f"duplicate track id: {track_id}")
        track_ids.add(track_id)
        track_name = track.get("name")
        if isinstance(track_name, str) and track_name:
            if track_name in track_names:
                result["warnings"].append(f"duplicate track name: {track_name}")
            track_names.add(track_name)
        segments = track.get("segments")
        if not isinstance(segments, list):
            result["errors"].append(f"track {track_index} segments must be an array")
            continue
        for segment_index, segment in enumerate(segments):
            if not isinstance(segment, dict):
                result["errors"].append(f"track {track_index} segment {segment_index} is not an object")
                continue
            segment_id = str(segment.get("id", ""))
            if segment_id and segment_id in segment_ids:
                result["errors"].append(f"duplicate segment id: {segment_id}")
            segment_ids.add(segment_id)
            target = segment.get("target_timerange")
            if not isinstance(target, dict) or not isinstance(target.get("duration"), (int, float)):
                result["errors"].append(f"track {track_index} segment {segment_index} has invalid target_timerange")
            else:
                start, duration = target.get("start", 0), target["duration"]
                if not isinstance(start, (int, float)) or start < 0 or duration <= 0:
                    result["errors"].append(f"track {track_index} segment {segment_index} has non-positive timing")
                elif isinstance(start, (int, float)):
                    max_end = max(max_end, int(start) + int(duration))
            material_id = segment.get("material_id")
            if material_id and material_id not in material_by_id:
                result["errors"].append(f"track {track_index} segment {segment_index} references missing material {material_id}")
            for ref in segment.get("extra_material_refs", []) or []:
                if ref and ref not in material_by_id:
                    result["warnings"].append(f"segment {segment_id or segment_index} references unknown resource {ref}")
    root_duration = data.get("duration", 0)
    if isinstance(root_duration, (int, float)) and root_duration < max_end:
        result["warnings"].append(f"project duration {root_duration} is shorter than timeline end {max_end}")
    for pool in ("videos", "audios"):
        for item in pools.get(pool, []):
            if not isinstance(item, dict) or not item.get("path"):
                continue
            resolved = resolve_material_path(path, item["path"])
            if resolved is None or not resolved.is_file():
                result["errors"].append(f"missing {pool[:-1]} file for {item.get('id')}: {item['path']}")
    result["counts"] = {"tracks": len(tracks), "segments": len(segment_ids), "materials": len(material_by_id)}
    result["ok"] = not result["errors"]
    return result


def list_draft_resources(path: Path, kind: str | None = None) -> list[dict]:
    """List material IDs and local paths stored in a readable draft."""
    content = project_content_path(path)
    data, _ = decode_file(content, install_dir=None)
    materials = data.get("materials") if isinstance(data.get("materials"), dict) else {}
    allowed = {kind} if kind else {name for name, items in materials.items() if isinstance(items, list)}
    referenced: dict[str, int] = {}
    for track in data.get("tracks", []) if isinstance(data.get("tracks"), list) else []:
        for segment in track.get("segments", []) if isinstance(track, dict) else []:
            if isinstance(segment, dict) and segment.get("material_id"):
                key = str(segment["material_id"])
                referenced[key] = referenced.get(key, 0) + 1
            if isinstance(segment, dict):
                for ref in segment.get("extra_material_refs", []) or []:
                    referenced[str(ref)] = referenced.get(str(ref), 0) + 1
    output: list[dict] = []
    for pool in sorted(allowed):
        items = materials.get(pool)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_path = item.get("path")
            resolved = resolve_material_path(path, raw_path)
            output.append({
                "pool": pool,
                "id": item.get("id"),
                "type": item.get("type"),
                "name": item.get("name") or item.get("material_name") or item.get("resource_name"),
                "resource_id": item.get("resource_id") or item.get("sticker_id"),
                "path": raw_path,
                "exists": resolved.is_file() if resolved else None,
                "referenced_by_segments": referenced.get(str(item.get("id")), 0),
            })
    return output


def _read_layout(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def to_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)
