from __future__ import annotations

import copy
import math
import uuid
from pathlib import Path
from typing import Any

from .native_codec import update_project_json
from .timeline import _project, _segment, _track


def _catalog_match(effect: dict[str, Any]):
    from pyJianYingDraft.metadata import AudioSceneEffectType, SpeechToSongType, ToneEffectType

    for category, catalog in (("sound_effect", AudioSceneEffectType), ("tone", ToneEffectType),
                              ("speech_to_song", SpeechToSongType)):
        for member in catalog:
            if str(member.value.resource_id) == str(effect.get("resource_id")):
                return category, member.value
    return None, None


def effect_category(effect: dict[str, Any]) -> str | None:
    category = effect.get("category_id")
    if category in {"sound_effect", "tone", "speech_to_song"}:
        return category
    return _catalog_match(effect)[0]


def _bounds(parameter: dict[str, Any], effect: dict[str, Any], index: int) -> tuple[float, float] | None:
    if parameter.get("min_value") is not None and parameter.get("max_value") is not None:
        low, high = parameter["min_value"], parameter["max_value"]
    else:
        _, meta = _catalog_match(effect)
        if meta is None or not 0 <= index < len(meta.params):
            return None
        definition = meta.params[index]
        # The app may remove parameterIndex for index zero, but a different
        # name must never silently select an unrelated catalogue parameter.
        if parameter.get("name") not in (None, definition.name):
            return None
        low, high = definition.min_value, definition.max_value
    try:
        low, high = float(low), float(high)
    except (TypeError, ValueError):
        return None
    return (low, high) if math.isfinite(low) and math.isfinite(high) and high > low else None


def describe_audio_effect(effect: dict[str, Any]) -> dict[str, Any]:
    parameters = []
    for position, parameter in enumerate(effect.get("audio_adjust_params") or []):
        index = parameter.get("parameterIndex", position)
        bounds = _bounds(parameter, effect, index) if isinstance(index, int) else None
        raw = parameter.get("value")
        percent = None
        if bounds and isinstance(raw, (int, float)) and math.isfinite(raw):
            percent = round((raw - bounds[0]) * 100 / (bounds[1] - bounds[0]), 6)
        parameters.append({"index": index, "name": parameter.get("name"),
                           "value": raw, "percent": percent})
    return {"category": effect_category(effect), "resource_id": effect.get("resource_id"),
            "parameters": parameters}


def _selection(content: dict[str, Any], track_name: str, index: int, material_id: str):
    if _track(content, track_name).get("type") != "audio":
        raise ValueError("This operation requires an audio track")
    segment = _segment(content, track_name, index)
    effects = content.get("materials", {}).get("audio_effects") or []
    matches = [item for item in effects if item.get("id") == material_id]
    if material_id not in (segment.get("extra_material_refs") or []) or len(matches) != 1:
        raise ValueError("The selected segment must reference exactly one matching audio effect")
    return segment, effects, matches[0]


def _used_elsewhere(content: dict[str, Any], segment: dict[str, Any], material_id: str) -> bool:
    return any(other is not segment and material_id in (other.get("extra_material_refs") or [])
               for track in content.get("tracks", []) for other in (track.get("segments") or []))


def edit_audio_effect(root: Path, name: str, track_name: str, segment_index: int,
                      material_id: str, *, parameters: dict[int, float]) -> dict[str, Any]:
    if not parameters:
        raise ValueError("Provide at least one --set INDEX=VALUE")
    for index, value in parameters.items():
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValueError("Parameter indices must be nonnegative integers")
        if not math.isfinite(value) or not 0 <= value <= 100:
            raise ValueError("Parameter values must be finite numbers between 0 and 100")
    project = _project(root, name)
    result = {}

    def mutate(content: dict[str, Any]) -> None:
        segment, effects, effect = _selection(content, track_name, segment_index, material_id)
        updated = copy.deepcopy(effect)
        parameter_map = {}
        for position, param in enumerate(updated.get("audio_adjust_params") or []):
            index = param.get("parameterIndex", position)
            if not isinstance(index, int) or index in parameter_map:
                raise ValueError("Audio effect contains ambiguous parameter indices")
            parameter_map[index] = param
        for index, percent in parameters.items():
            if index not in parameter_map:
                raise ValueError(f"Audio effect has no parameter {index}")
            parameter = parameter_map[index]
            bounds = _bounds(parameter, updated, index)
            if bounds is None:
                raise ValueError(f"Cannot determine parameter {index}'s range; preserve this effect until its schema is known")
            parameter["value"] = bounds[0] + (bounds[1] - bounds[0]) * percent / 100
        if _used_elsewhere(content, segment, material_id):
            updated["id"] = uuid.uuid4().hex
            effects.append(updated)
            segment["extra_material_refs"] = [updated["id"] if ref == material_id else ref
                                               for ref in segment["extra_material_refs"]]
        else:
            effect.clear()
            effect.update(updated)
        result.update(material_id=updated["id"], previous_material_id=material_id,
                      **describe_audio_effect(updated))

    update_project_json(project, mutate)
    return {"draft": str(project), "track": track_name, "segment": segment_index, **result}


def remove_audio_effect(root: Path, name: str, track_name: str, segment_index: int,
                        material_id: str) -> dict[str, Any]:
    project = _project(root, name)
    result = {}

    def mutate(content: dict[str, Any]) -> None:
        segment, effects, _ = _selection(content, track_name, segment_index, material_id)
        shared = _used_elsewhere(content, segment, material_id)
        segment["extra_material_refs"] = [ref for ref in segment["extra_material_refs"] if ref != material_id]
        if not shared:
            effects[:] = [effect for effect in effects if effect.get("id") != material_id]
        result["material_retained_for_other_segments"] = shared

    update_project_json(project, mutate)
    return {"draft": str(project), "track": track_name, "segment": segment_index,
            "material_id": material_id, "removed": True, **result}


def clear_audio_effects(root: Path, name: str, track_name: str, segment_index: int) -> Path:
    """Remove all audio effects attached to one audio segment."""
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track.get("type") != "audio":
            raise ValueError("Audio effects require an audio track")
        segment = _segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        pool = materials.get("audio_effects", [])
        effect_ids = {item.get("id") for item in pool if item.get("id")}
        refs = segment.setdefault("extra_material_refs", [])
        removed = {ref for ref in refs if ref in effect_ids}
        if not removed:
            raise ValueError("The selected segment has no audio effect")
        refs[:] = [ref for ref in refs if ref not in removed]
        still_used = {ref for track_item in content.get("tracks", [])
                      for segment_item in track_item.get("segments", [])
                      for ref in segment_item.get("extra_material_refs", [])}
        materials["audio_effects"] = [item for item in pool
                                       if item.get("id") not in removed or item.get("id") in still_used]

    update_project_json(project, mutate)
    return project
