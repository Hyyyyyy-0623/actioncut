from __future__ import annotations

from pathlib import Path
from typing import Any
import copy
import math
import uuid

from .native_codec import project_content_path, update_project_json


def _project(root: Path, name: str) -> Path:
    project = (root / name).resolve()
    if not project_content_path(project).is_file():
        raise FileNotFoundError(f"draft content file not found: {project}")
    return project


def _track(content: dict[str, Any], name: str) -> dict[str, Any]:
    matches = [item for item in content.get("tracks", []) if item.get("name") == name]
    if len(matches) != 1:
        raise ValueError(f"Expected one track named '{name}', found {len(matches)}")
    return matches[0]


def _segment(content: dict[str, Any], track_name: str, index: int) -> dict[str, Any]:
    track = _track(content, track_name)
    segments = track.get("segments", [])
    if not isinstance(segments, list) or not 0 <= index < len(segments):
        raise IndexError(f"segment index {index} out of range for track '{track_name}'")
    return segments[index]


def add_track(root: Path, draft_name: str, track_name: str, track_type: str, index: int | None = None) -> Path:
    """Create an empty timeline track, optionally at an absolute track index."""
    allowed = {"video", "audio", "text", "sticker", "filter", "effect"}
    if track_type not in allowed:
        raise ValueError(f"track type must be one of: {', '.join(sorted(allowed))}")
    if not track_name.strip():
        raise ValueError("track name cannot be empty")
    if index is not None and index < 0:
        raise ValueError("track index cannot be negative")
    project = _project(root, draft_name)

    def mutate(content: dict[str, Any]) -> None:
        tracks = content.setdefault("tracks", [])
        if any(item.get("name") == track_name for item in tracks):
            raise ValueError(f"A track named '{track_name}' already exists")
        track = {
            "attribute": 0,
            "flag": 0,
            "id": uuid.uuid4().hex,
            "type": track_type,
            "segments": [],
            "name": track_name,
            "is_default_name": False,
            "jianying_tool_track": True,
        }
        if index is None or index >= len(tracks):
            tracks.append(track)
        else:
            tracks.insert(index, track)

    update_project_json(project, mutate)
    return project


def move_track(root: Path, draft_name: str, track_name: str, target_index: int) -> Path:
    """Move one timeline track to an absolute position in the tracks array."""
    if isinstance(target_index, bool) or target_index < 0:
        raise ValueError("track index cannot be negative")
    project = _project(root, draft_name)

    def mutate(content: dict[str, Any]) -> None:
        tracks = content.get("tracks", [])
        if not isinstance(tracks, list):
            raise ValueError("draft has no valid tracks list")
        matches = [index for index, item in enumerate(tracks) if item.get("name") == track_name]
        if len(matches) != 1:
            raise ValueError(f"Expected one track named '{track_name}', found {len(matches)}")
        if target_index >= len(tracks):
            raise ValueError(f"track index must be between 0 and {len(tracks) - 1}")
        current_index = matches[0]
        track = tracks.pop(current_index)
        tracks.insert(target_index, track)

    update_project_json(project, mutate)
    return project


def rename_track(root: Path, draft_name: str, track_name: str, new_name: str) -> Path:
    """Rename one timeline track while preserving its segments and resources."""
    if not new_name or not new_name.strip():
        raise ValueError("new track name cannot be empty")
    project = _project(root, draft_name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track_name != new_name and any(item.get("name") == new_name for item in content.get("tracks", [])):
            raise ValueError(f"A track named '{new_name}' already exists")
        track["name"] = new_name

    update_project_json(project, mutate)
    return project


def shift_track(root: Path, draft_name: str, track_name: str, delta: float) -> Path:
    """Shift every segment on a track by a signed number of seconds."""
    if not math.isfinite(delta):
        raise ValueError("track shift must be finite")
    project = _project(root, draft_name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        segments = track.get("segments", [])
        delta_us = round(delta * 1_000_000)
        ranges = [_range(segment, "target_timerange") for segment in segments]
        if any(item["start"] + delta_us < 0 for item in ranges):
            raise ValueError("track shift would place a segment before time zero")
        for segment, current in zip(segments, ranges):
            segment["target_timerange"] = {"start": current["start"] + delta_us,
                                            "duration": current["duration"]}
        segments.sort(key=lambda item: int((item.get("target_timerange") or {}).get("start", 0)))
        _recompute_duration(content)

    update_project_json(project, mutate)
    return project


def set_track_mute(root: Path, draft_name: str, track_name: str, muted: bool) -> Path:
    """Mute or unmute an entire audio/video track."""
    if type(muted) is not bool:
        raise ValueError("muted must be a boolean")
    project = _project(root, draft_name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track.get("type") not in {"audio", "video"}:
            raise ValueError("track mute is only supported for audio or video tracks")
        track["attribute"] = 1 if muted else 0

    update_project_json(project, mutate)
    return project


def set_segment_visibility(root: Path, draft_name: str, track_name: str,
                           segment_index: int, visible: bool) -> Path:
    """Show or hide one timeline segment without removing its media."""
    if type(visible) is not bool:
        raise ValueError("visible must be a boolean")
    project = _project(root, draft_name)

    def mutate(content: dict[str, Any]) -> None:
        segment = _segment(content, track_name, segment_index)
        segment["visible"] = visible

    update_project_json(project, mutate)
    return project


def move_segment(root: Path, draft_name: str, source_track_name: str,
                 target_track_name: str, segment_index: int,
                 target_start: float | None = None) -> Path:
    """Move one segment between compatible tracks and optionally change its start time."""
    if target_start is not None and (not math.isfinite(target_start) or target_start < 0):
        raise ValueError("target-start must be a nonnegative finite number")
    project = _project(root, draft_name)

    def mutate(content: dict[str, Any]) -> None:
        source_track = _track(content, source_track_name)
        target_track = _track(content, target_track_name)
        source_type = source_track.get("type")
        target_type = target_track.get("type")
        compatible = ((source_type == target_type) or
                      ({source_type, target_type} <= {"text", "subtitle"}))
        if not compatible:
            raise ValueError("source and target tracks must have compatible types")
        source_segments = source_track.get("segments", [])
        if not isinstance(source_segments, list) or not 0 <= segment_index < len(source_segments):
            raise IndexError(f"segment index {segment_index} out of range for track '{source_track_name}'")
        moved = source_segments.pop(segment_index)
        current = _range(moved, "target_timerange")
        start_us = current["start"] if target_start is None else round(target_start * 1_000_000)
        target_segments = target_track.setdefault("segments", [])
        for existing in target_segments:
            interval = _range(existing, "target_timerange")
            if start_us < interval["start"] + interval["duration"] and interval["start"] < start_us + current["duration"]:
                raise ValueError("moved segment overlaps an existing segment on the target track")
        moved["target_timerange"] = {"start": start_us, "duration": current["duration"]}
        moved["render_index"] = content.get("tracks", []).index(target_track)
        moved["track_render_index"] = 0
        target_segments.append(moved)
        target_segments.sort(key=lambda item: int((item.get("target_timerange") or {}).get("start", 0)))
        _recompute_duration(content)

    update_project_json(project, mutate)
    return project


def _range(segment: dict[str, Any], key: str) -> dict[str, int]:
    value = segment.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"segment has no {key}")
    try:
        start = int(value.get("start", 0))
        duration = int(value["duration"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"segment has invalid {key}") from exc
    if duration <= 0:
        raise ValueError(f"segment {key}.duration must be positive")
    return {"start": start, "duration": duration}


def _recompute_duration(content: dict[str, Any]) -> None:
    end = 0
    for track in content.get("tracks", []):
        for segment in track.get("segments", []):
            try:
                target = _range(segment, "target_timerange")
            except ValueError:
                continue
            end = max(end, target["start"] + target["duration"])
    content["duration"] = end


def _set_speed_resource(content: dict[str, Any], segment: dict[str, Any], speed: float) -> None:
    """Keep segment speed and its resource consistent without changing a shared clip."""
    from pyJianYingDraft.segment import Speed

    resources = content.setdefault("materials", {}).setdefault("speeds", [])
    refs = segment.setdefault("extra_material_refs", [])
    matches = [item for item in resources if item.get("id") in refs]
    if len(matches) > 1:
        raise ValueError("Selected segment references multiple speed resources")
    if matches:
        resource = matches[0]
        resource_id = resource["id"]
        shared = any(other is not segment and resource_id in (other.get("extra_material_refs") or [])
                     for track in content.get("tracks", []) for other in track.get("segments", []))
        if shared:
            resource = copy.deepcopy(resource)
            resource["id"] = uuid.uuid4().hex
            resources.append(resource)
            refs[:] = [resource["id"] if ref == resource_id else ref for ref in refs]
    else:
        resource = Speed(speed).export_json()
        resources.append(resource)
        refs.append(resource["id"])
    resource.update(speed=speed, mode=0, curve_speed=None)


def edit_segment(
    root: Path,
    name: str,
    track_name: str,
    segment_index: int,
    *,
    source_start: float | None = None,
    source_duration: float | None = None,
    target_start: float | None = None,
    speed: float | None = None,
    volume: float | None = None,
    mute: bool | None = None,
    fade_in: float | None = None,
    fade_out: float | None = None,
    reverse: bool | None = None,
    change_pitch: bool | None = None,
) -> Path:
    """Edit source/target timing, speed, and volume for one timeline segment."""
    for label, value in (("speed", speed), ("volume", volume), ("source-start", source_start),
                         ("source-duration", source_duration), ("target-start", target_start),
                         ("fade-in", fade_in), ("fade-out", fade_out)):
        if value is not None and not math.isfinite(value):
            raise ValueError(f"{label} must be finite")
    if speed is not None and speed <= 0:
        raise ValueError("speed must be greater than zero")
    if volume is not None and volume < 0:
        raise ValueError("volume cannot be negative")
    if source_start is not None and source_start < 0:
        raise ValueError("source-start cannot be negative")
    if source_duration is not None and source_duration <= 0:
        raise ValueError("source-duration must be greater than zero")
    if target_start is not None and target_start < 0:
        raise ValueError("target-start cannot be negative")
    if fade_in is not None and fade_in < 0 or fade_out is not None and fade_out < 0:
        raise ValueError("fade durations cannot be negative")
    if not any(value is not None for value in (source_start, source_duration, target_start, speed, volume, fade_in, fade_out, reverse, change_pitch, mute)):
        raise ValueError("provide at least one timing, speed, volume, pitch, mute, or fade change")
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        segment = _segment(content, track_name, segment_index)
        source = _range(segment, "source_timerange")
        target = _range(segment, "target_timerange")
        if source_start is not None:
            source["start"] = round(source_start * 1_000_000)
        if source_duration is not None:
            source["duration"] = round(source_duration * 1_000_000)
        if source_start is not None or source_duration is not None:
            segment["source_timerange"] = source
        if target_start is not None:
            target["start"] = round(target_start * 1_000_000)
        if speed is not None:
            segment["speed"] = speed
            target["duration"] = round(source["duration"] / speed)
            _set_speed_resource(content, segment, speed)
        elif source_duration is not None:
            current_speed = float(segment.get("speed") or source["duration"] / target["duration"])
            target["duration"] = round(source["duration"] / current_speed)
        segment["target_timerange"] = target
        if source["duration"] <= 0 or target["duration"] <= 0:
            raise ValueError("source and target durations must be at least one microsecond")
        for other in track.get("segments", []):
            if other is segment:
                continue
            other_range = _range(other, "target_timerange")
            if target["start"] < other_range["start"] + other_range["duration"] and other_range["start"] < target["start"] + target["duration"]:
                raise ValueError("edited segment overlaps an existing segment on this track")
        if volume is not None:
            segment["volume"] = volume
            if volume > 0:
                segment["last_nonzero_volume"] = volume
        elif mute is True:
            current_volume = float(segment.get("volume", 1.0) or 0.0)
            if current_volume > 0:
                segment["last_nonzero_volume"] = current_volume
            segment["volume"] = 0.0
        elif mute is False and float(segment.get("volume", 1.0) or 0.0) == 0.0:
            segment["volume"] = float(segment.get("last_nonzero_volume", 1.0) or 1.0)
        if reverse is not None:
            segment["reverse"] = bool(reverse)
        if change_pitch is not None:
            segment["is_tone_modify"] = bool(change_pitch)
        if fade_in is not None or fade_out is not None:
            if track.get("type") != "audio":
                raise ValueError("fade options can only be applied to audio tracks")
            materials = content.setdefault("materials", {})
            fades = materials.setdefault("audio_fades", [])
            refs = segment.setdefault("extra_material_refs", [])
            existing = next((item for item in fades if item.get("id") in refs), None)
            in_us = round((fade_in if fade_in is not None else (existing or {}).get("fade_in_duration", 0) / 1_000_000) * 1_000_000)
            out_us = round((fade_out if fade_out is not None else (existing or {}).get("fade_out_duration", 0) / 1_000_000) * 1_000_000)
            if in_us == 0 and out_us == 0:
                if existing:
                    fades[:] = [item for item in fades if item is not existing]
                    refs[:] = [item for item in refs if item != existing.get("id")]
            else:
                if existing is None:
                    existing = {"id": uuid.uuid4().hex, "type": "audio_fade"}
                    fades.append(existing)
                    refs.append(existing["id"])
                existing["fade_in_duration"] = in_us
                existing["fade_out_duration"] = out_us
        track["segments"].sort(key=lambda item: int((item.get("target_timerange") or {}).get("start", 0)))
        _recompute_duration(content)

    update_project_json(project, mutate)
    return project


def split_segment(root: Path, name: str, track_name: str, segment_index: int, at: float) -> Path:
    """Split a video, audio, text, or subtitle segment at a local offset."""
    if not isinstance(at, (int, float)) or at <= 0:
        raise ValueError("split time must be greater than zero")
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track.get("type") not in {"video", "audio", "text", "subtitle"}:
            raise ValueError("only video, audio, text, and subtitle tracks can be split")
        segments = track.get("segments", [])
        if not isinstance(segments, list) or not 0 <= segment_index < len(segments):
            raise IndexError(f"segment index {segment_index} out of range for track '{track_name}'")
        original = segments[segment_index]
        target = _range(original, "target_timerange")
        try:
            source = _range(original, "source_timerange")
        except ValueError:
            # Text/subtitle segments often omit a source timerange; their
            # source clock is the same as their target clock.
            source = dict(target)
        cut_target = round(at * 1_000_000)
        if cut_target >= target["duration"]:
            raise ValueError("split time must be inside the segment")
        speed = float(original.get("speed") or source["duration"] / target["duration"])
        cut_source = round(cut_target * speed)
        if cut_source <= 0 or cut_source >= source["duration"]:
            raise ValueError("split point is outside the source timerange")
        import copy
        right = copy.deepcopy(original)
        right["id"] = uuid.uuid4().hex
        original["target_timerange"] = {"start": target["start"], "duration": cut_target}
        original["source_timerange"] = {"start": source["start"], "duration": cut_source}
        right["target_timerange"] = {"start": target["start"] + cut_target, "duration": target["duration"] - cut_target}
        right["source_timerange"] = {"start": source["start"] + cut_source, "duration": source["duration"] - cut_source}
        # A transition belongs to the outgoing portion, so move it to the
        # newly-created right segment when one was present.
        transition_id = None
        if isinstance(original.get("transition"), dict):
            transition_id = original["transition"].get("id")
            original.pop("transition", None)
        else:
            transition_ids = {item.get("id") for item in content.get("materials", {}).get("transitions", [])}
            transition_id = next((ref for ref in original.get("extra_material_refs", []) if ref in transition_ids), None)
        if transition_id:
            original["extra_material_refs"] = [ref for ref in original.get("extra_material_refs", []) if ref != transition_id]
            right.setdefault("extra_material_refs", []).append(transition_id)
        segments.insert(segment_index + 1, right)
        _recompute_duration(content)

    update_project_json(project, mutate)
    return project


def duplicate_segment(root: Path, name: str, track_name: str, segment_index: int,
                      target_start: float | None = None) -> Path:
    """Duplicate one timeline segment, optionally placing it at a new start."""
    if target_start is not None and target_start < 0:
        raise ValueError("target start cannot be negative")
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track.get("type") not in {"video", "audio", "text", "subtitle"}:
            raise ValueError("only video, audio, text, and subtitle tracks can be duplicated")
        segments = track.get("segments", [])
        if not isinstance(segments, list) or not 0 <= segment_index < len(segments):
            raise IndexError(f"segment index {segment_index} out of range for track '{track_name}'")
        import copy
        source = segments[segment_index]
        duplicate = copy.deepcopy(source)
        duplicate["id"] = uuid.uuid4().hex
        target = _range(source, "target_timerange")
        duplicate["target_timerange"] = {
            "start": target["start"] + target["duration"] if target_start is None else round(target_start * 1_000_000),
            "duration": target["duration"],
        }
        # A transition is a relationship to the following segment and must
        # not be copied as a second transition from the duplicate.
        transition_ids = {item.get("id") for item in content.get("materials", {}).get("transitions", [])}
        duplicate.pop("transition", None)
        duplicate["extra_material_refs"] = [ref for ref in duplicate.get("extra_material_refs", []) if ref not in transition_ids]
        segments.insert(segment_index + 1, duplicate)
        _recompute_duration(content)

    update_project_json(project, mutate)
    return project


def delete_segment(root: Path, name: str, track_name: str, segment_index: int) -> Path:
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        segments = track.get("segments", [])
        if not isinstance(segments, list) or not 0 <= segment_index < len(segments):
            raise IndexError(f"segment index {segment_index} out of range for track '{track_name}'")
        removed = segments.pop(segment_index)
        transition = removed.get("transition") if isinstance(removed, dict) else None
        transition_id = transition.get("id") if isinstance(transition, dict) else None
        if transition_id:
            materials = content.setdefault("materials", {})
            materials["transitions"] = [
                item for item in materials.get("transitions", []) if item.get("id") != transition_id
            ]
        # Dedicated filter/effect segments own their material through
        # ``material_id`` rather than ``extra_material_refs``.  Drop that
        # resource when no remaining segment uses it.
        if track.get("type") in {"filter", "effect"}:
            material_id = removed.get("material_id")
            if material_id:
                used = any(
                    material_id == item.get("material_id") or material_id in (item.get("extra_material_refs") or [])
                    for other_track in content.get("tracks", [])
                    for item in (other_track.get("segments") or [])
                )
                if not used:
                    materials = content.setdefault("materials", {})
                    category = "effects" if track.get("type") == "filter" else "video_effects"
                    materials[category] = [item for item in materials.get(category, []) if item.get("id") != material_id]
        _recompute_duration(content)

    update_project_json(project, mutate)
    return project


def delete_track(root: Path, name: str, track_name: str) -> Path:
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        tracks = content.get("tracks", [])
        matches = [item for item in tracks if item.get("name") == track_name]
        if len(matches) != 1:
            raise ValueError(f"Expected one track named '{track_name}', found {len(matches)}")
        removed_track = matches[0]
        content["tracks"] = [item for item in tracks if item.get("name") != track_name]
        removed_ids = {
            segment.get("transition", {}).get("id")
            for segment in matches[0].get("segments", [])
            if isinstance(segment.get("transition"), dict)
        }
        materials = content.setdefault("materials", {})
        materials["transitions"] = [
            item for item in materials.get("transitions", []) if item.get("id") not in removed_ids
        ]
        if removed_track.get("type") in {"effect", "filter"}:
            removed_ids = {item.get("material_id") for item in removed_track.get("segments", [])}
            still_used = {
                ref
                for track in content.get("tracks", [])
                for segment in (track.get("segments") or [])
                for ref in ([segment.get("material_id")] + list(segment.get("extra_material_refs") or []))
                if ref
            }
            category = "effects" if removed_track.get("type") == "filter" else "video_effects"
            materials[category] = [item for item in materials.get(category, [])
                                   if item.get("id") not in removed_ids or item.get("id") in still_used]
        _recompute_duration(content)

    update_project_json(project, mutate)
    return project
