from __future__ import annotations

import math
import copy
import uuid
from pathlib import Path
from typing import Any

from .native_codec import update_project_json
from .timeline import _project, _range, _recompute_duration, _segment, _track


KEYFRAME_PROPERTIES = {
    "position_x": "KFTypePositionX",
    "position_y": "KFTypePositionY",
    "rotation": "KFTypeRotation",
    "scale": "KFTypeScaleX",
    "alpha": "KFTypeAlpha",
    "saturation": "KFTypeSaturation",
    "contrast": "KFTypeContrast",
    "brightness": "KFTypeBrightness",
    "volume": "KFTypeVolume",
}


def _number(name: str, value: float, low: float | None = None, high: float | None = None) -> None:
    if not math.isfinite(value) or (low is not None and value < low) or (high is not None and value > high):
        raise ValueError(f"Invalid {name}: {value}")


def _visual_segment(content: dict, track_name: str, index: int) -> dict:
    if _track(content, track_name).get("type") not in {"video", "text", "sticker"}:
        raise ValueError("This operation requires a video, text, or sticker track")
    return _segment(content, track_name, index)


def transform_segment(
    root: Path, name: str, track_name: str, segment_index: int, *,
    x: float | None = None, y: float | None = None, scale: float | None = None,
    scale_x: float | None = None, scale_y: float | None = None,
    rotation: float | None = None, opacity: float | None = None,
    flip_horizontal: bool | None = None, flip_vertical: bool | None = None,
) -> Path:
    values = {"x": x, "y": y, "scale": scale, "scale_x": scale_x, "scale_y": scale_y,
              "rotation": rotation, "opacity": opacity}
    if all(v is None for v in values.values()) and flip_horizontal is None and flip_vertical is None:
        raise ValueError("Provide at least one transform option")
    for key, value in values.items():
        if value is not None:
            _number(key, value)
    for key, value in (("scale", scale), ("scale_x", scale_x), ("scale_y", scale_y)):
        if value is not None and value <= 0:
            raise ValueError(f"{key} must be greater than zero")
    if opacity is not None:
        _number("opacity", opacity, 0, 1)
    if scale is not None and (scale_x is not None or scale_y is not None):
        raise ValueError("Use --scale or --scale-x/--scale-y, not both")
    project = _project(root, name)

    def mutate(content: dict) -> None:
        segment = _visual_segment(content, track_name, segment_index)
        animated = {item.get("property_type") for item in segment.get("common_keyframes", []) if item.get("keyframe_list")}
        props = {"x": "KFTypePositionX", "y": "KFTypePositionY", "rotation": "KFTypeRotation",
                 "opacity": "KFTypeAlpha", "scale_x": "KFTypeScaleX", "scale_y": "KFTypeScaleY"}
        conflicts = {prop for key, prop in props.items() if values[key] is not None} & animated
        if scale is not None:
            conflicts |= animated & {"KFTypeScaleX", "KFTypeScaleY"}
        if conflicts:
            raise ValueError("These properties already have keyframes; edit or clear those keyframes first")
        clip = segment.get("clip")
        if not isinstance(clip, dict):
            clip = segment["clip"] = {}
        for key, value in (("x", x), ("y", y)):
            if value is not None:
                clip.setdefault("transform", {})[key] = value
        if scale is not None:
            clip.setdefault("scale", {}).update(x=scale, y=scale)
            segment.setdefault("uniform_scale", {}).update(on=True, value=1.0)
        elif scale_x is not None or scale_y is not None:
            for key, value in (("x", scale_x), ("y", scale_y)):
                if value is not None:
                    clip.setdefault("scale", {})[key] = value
            segment.setdefault("uniform_scale", {}).update(on=False, value=1.0)
        if rotation is not None:
            clip["rotation"] = rotation
        if opacity is not None:
            clip["alpha"] = opacity
        for key, value in (("horizontal", flip_horizontal), ("vertical", flip_vertical)):
            if value is not None:
                clip.setdefault("flip", {})[key] = value

    update_project_json(project, mutate)
    return project


def crop_segment(
    root: Path, name: str, track_name: str, segment_index: int, *,
    left: float | None = None, top: float | None = None,
    right: float | None = None, bottom: float | None = None,
) -> Path:
    """Set a video's normalized crop rectangle (origin at the top-left)."""
    values = {"left": left, "top": top, "right": right, "bottom": bottom}
    if all(value is None for value in values.values()):
        raise ValueError("Provide at least one crop edge")
    for key, value in values.items():
        if value is not None:
            _number(key, value, 0, 1)
    project = _project(root, name)

    def mutate(content: dict) -> None:
        if _track(content, track_name).get("type") != "video":
            raise ValueError("Crop requires a video track")
        segment = _segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        videos = materials.setdefault("videos", [])
        material = next((item for item in videos if item.get("id") == segment.get("material_id")), None)
        if material is None:
            raise ValueError("Video material was not found")
        current = material.get("crop") if isinstance(material.get("crop"), dict) else {}
        crop = {
            "upper_left_x": float(current.get("upper_left_x", 0.0)),
            "upper_left_y": float(current.get("upper_left_y", 0.0)),
            "upper_right_x": float(current.get("upper_right_x", 1.0)),
            "upper_right_y": float(current.get("upper_right_y", 0.0)),
            "lower_left_x": float(current.get("lower_left_x", 0.0)),
            "lower_left_y": float(current.get("lower_left_y", 1.0)),
            "lower_right_x": float(current.get("lower_right_x", 1.0)),
            "lower_right_y": float(current.get("lower_right_y", 1.0)),
        }
        crop.update({
            "upper_left_x": left if left is not None else crop["upper_left_x"],
            "upper_left_y": top if top is not None else crop["upper_left_y"],
            "upper_right_x": right if right is not None else crop["upper_right_x"],
            "upper_right_y": top if top is not None else crop["upper_right_y"],
            "lower_left_x": left if left is not None else crop["lower_left_x"],
            "lower_left_y": bottom if bottom is not None else crop["lower_left_y"],
            "lower_right_x": right if right is not None else crop["lower_right_x"],
            "lower_right_y": bottom if bottom is not None else crop["lower_right_y"],
        })
        if not (crop["upper_left_x"] < crop["upper_right_x"] and crop["lower_left_x"] < crop["lower_right_x"]
                and crop["upper_left_y"] < crop["lower_left_y"] and crop["upper_right_y"] < crop["lower_right_y"]):
            raise ValueError("crop edges must form a non-empty rectangle")
        shared = sum(1 for track in content.get("tracks", []) for item in track.get("segments", [])
                     if item.get("material_id") == material.get("id"))
        if shared > 1:
            cloned = copy.deepcopy(material)
            cloned["id"] = uuid.uuid4().hex
            cloned["material_id"] = cloned["id"]
            cloned["crop"] = crop
            videos.append(cloned)
            segment["material_id"] = cloned["id"]
        else:
            material["crop"] = crop

    update_project_json(project, mutate)
    return project


def set_keyframe(
    root: Path, name: str, track_name: str, segment_index: int, property_name: str, *,
    time: float | None = None, value: float | None = None, clear: bool = False,
) -> Path:
    from pyJianYingDraft.keyframe import Keyframe, KeyframeList, KeyframeProperty

    if property_name not in KEYFRAME_PROPERTIES:
        raise ValueError(f"Unsupported keyframe property: {property_name}")
    if clear:
        if time is not None or value is not None:
            raise ValueError("--clear cannot be combined with --time or --value")
    else:
        if time is None or value is None:
            raise ValueError("Keyframes require --time and --value")
        _number("time", time, 0)
        _number("value", value)
        if property_name == "alpha":
            _number("alpha", value, 0, 1)
        if property_name in {"saturation", "contrast", "brightness"}:
            _number(property_name, value, -1, 1)
        if property_name == "volume":
            _number("volume", value, 0)
        if property_name == "scale" and value <= 0:
            raise ValueError("scale must be greater than zero")
    prop = KEYFRAME_PROPERTIES[property_name]
    project = _project(root, name)

    def mutate(content: dict) -> None:
        if property_name == "volume":
            if _track(content, track_name).get("type") not in {"video", "audio"}:
                raise ValueError("Volume keyframes require video or audio")
            segment = _segment(content, track_name, segment_index)
        elif property_name in {"saturation", "contrast", "brightness"}:
            if _track(content, track_name).get("type") != "video":
                raise ValueError(f"{property_name} keyframes require a video track")
            segment = _segment(content, track_name, segment_index)
        else:
            segment = _visual_segment(content, track_name, segment_index)
        series = segment.setdefault("common_keyframes", [])
        if clear:
            series[:] = [item for item in series if item.get("property_type") != prop]
            return
        offset = round(time * 1_000_000)
        if offset > _range(segment, "target_timerange")["duration"]:
            raise ValueError("Keyframe time is outside the selected segment")
        if property_name == "scale":
            if any(item.get("property_type") == "KFTypeScaleY" for item in series):
                raise ValueError("Uniform scale cannot replace independent Y scale keyframes")
            if any(item.get("property_type") == prop for item in series) and not segment.get("uniform_scale", {}).get("on", True):
                raise ValueError("Existing independent X scale keyframes cannot be treated as uniform scale")
            segment.setdefault("uniform_scale", {}).update(on=True, value=1.0)
        matches = [item for item in series if item.get("property_type") == prop]
        if len(matches) > 1:
            raise ValueError("Multiple keyframe lists found for this property")
        if matches:
            target = matches[0]
        else:
            target = KeyframeList(KeyframeProperty(prop)).export_json()
            series.append(target)
        frames = target.setdefault("keyframe_list", [])
        frames[:] = [frame for frame in frames if frame.get("time_offset") != offset]
        frames.append(Keyframe(offset, value).export_json())
        frames.sort(key=lambda item: item["time_offset"])

    update_project_json(project, mutate)
    return project


def clear_keyframes(root: Path, name: str, track_name: str, segment_index: int) -> Path:
    """Remove every common keyframe series from one video or audio segment."""
    project = _project(root, name)

    def mutate(content: dict) -> None:
        segment = _segment(content, track_name, segment_index)
        if "common_keyframes" not in segment:
            raise ValueError("The selected segment has no keyframes")
        segment.pop("common_keyframes", None)

    update_project_json(project, mutate)
    return project


def adjust_segment(
    root: Path, name: str, track_name: str, segment_index: int, *,
    brightness: float | None = None, contrast: float | None = None,
    saturation: float | None = None,
) -> Path:
    """Apply fixed brightness/contrast/saturation values to a video segment.

    Jianying stores these controls in ``segment.common_keyframes``.  Writing
    equal values at both ends of the segment makes the adjustment explicit and
    keeps it constant for the whole clip while remaining compatible with the
    native keyframe representation.
    """
    values = {"brightness": brightness, "contrast": contrast, "saturation": saturation}
    if all(value is None for value in values.values()):
        raise ValueError("Provide at least one adjustment option")
    for key, value in values.items():
        if value is not None:
            _number(key, value, -1, 1)
    from pyJianYingDraft.keyframe import Keyframe, KeyframeList, KeyframeProperty

    project = _project(root, name)

    def mutate(content: dict) -> None:
        track = _track(content, track_name)
        if track.get("type") != "video":
            raise ValueError("Color adjustments require a video track")
        segment = _segment(content, track_name, segment_index)
        duration = _range(segment, "target_timerange")["duration"]
        series = segment.setdefault("common_keyframes", [])
        segment["enable_adjust"] = True
        for key, value in values.items():
            if value is None:
                continue
            prop = KEYFRAME_PROPERTIES[key]
            matches = [item for item in series if item.get("property_type") == prop]
            if len(matches) > 1:
                raise ValueError(f"Multiple keyframe lists found for {key}")
            target = matches[0] if matches else KeyframeList(KeyframeProperty(prop)).export_json()
            if not matches:
                series.append(target)
            frames = target.setdefault("keyframe_list", [])
            # A fixed adjustment must replace an existing animated series;
            # retaining interior points would make the result vary over time.
            frames[:] = []
            frames.extend([Keyframe(0, value).export_json(), Keyframe(duration, value).export_json()])
            frames.sort(key=lambda item: item["time_offset"])

    update_project_json(project, mutate)
    return project


def _catalog_type(kind: str):
    from pyJianYingDraft import FilterType, VideoSceneEffectType, VideoCharacterEffectType
    from pyJianYingDraft.metadata import (
        AudioSceneEffectType, GroupAnimationType, IntroType, MaskType, OutroType,
        MixModeType, SpeechToSongType, TextIntro, TextLoopAnim, TextOutro, ToneEffectType,
    )

    classes = {
        "filter": FilterType, "video-effect": VideoSceneEffectType, "face-effect": VideoCharacterEffectType,
        "animation-in": IntroType, "animation-out": OutroType, "animation-group": GroupAnimationType,
        "text-animation-in": TextIntro, "text-animation-out": TextOutro, "text-animation-loop": TextLoopAnim,
        "mask": MaskType,
        "mix-mode": MixModeType,
        "audio-scene": AudioSceneEffectType, "audio-tone": ToneEffectType,
        "audio-speech-to-song": SpeechToSongType,
    }
    if kind not in classes:
        raise ValueError(f"Unknown resource kind: {kind}")
    return classes[kind]


def list_resources(kind: str, query: str = "", limit: int = 20, free_only: bool = False) -> dict:
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    matches = []
    for item in _catalog_type(kind):
        meta = item.value
        display_name = getattr(meta, "name", getattr(meta, "title", item.name))
        if query.casefold() not in (item.name + " " + display_name).casefold():
            continue
        if free_only and getattr(meta, "is_vip", False):
            continue
        matches.append({
            "name": item.name, "display_name": display_name, "is_vip": getattr(meta, "is_vip", False),
            "resource_id": meta.resource_id,
            "params": [{"index": i, "name": p.name, "default": p.default_value,
                        "min": p.min_value, "max": p.max_value} for i, p in enumerate(getattr(meta, "params", []))],
        })
    return {"kind": kind, "source": "pyJianYingDraft metadata (not installed-resource status)",
            "total": len(matches), "items": matches[:limit]}


def attach_effect(
    root: Path, name: str, track_name: str, segment_index: int, kind: str, effect_name: str, *,
    intensity: float = 100, params: list[float] | None = None,
) -> dict:
    from pyJianYingDraft.video_segment import Filter, VideoEffect

    meta = _catalog_type(kind).from_name(effect_name)
    if kind == "filter":
        _number("intensity", intensity, 0, 100)
        if params:
            raise ValueError("Filters use --intensity rather than effect parameters")
        effect = Filter(meta.value, intensity / 100).export_json()
        category = "effects"
    else:
        if params is not None and len(params) > len(meta.value.params):
            raise ValueError("Too many effect parameters; use resources to inspect parameter order")
        for value in params or []:
            _number("effect parameter", value, 0, 100)
        effect = VideoEffect(meta, params).export_json()
        category = "video_effects"
    project = _project(root, name)

    def mutate(content: dict) -> None:
        if _track(content, track_name).get("type") != "video":
            raise ValueError("Filters and video effects require a video track")
        segment = _segment(content, track_name, segment_index)
        refs = segment.setdefault("extra_material_refs", [])
        materials = content.setdefault("materials", {}).setdefault(category, [])
        if any(item.get("id") in refs and item.get("resource_id") == effect["resource_id"]
               and item.get("type") == effect["type"] for item in materials):
            raise ValueError("This effect is already attached; remove-effect can unlink it first")
        materials.append(effect)
        refs.append(effect["id"])
        if kind == "filter":
            segment["enable_lut"] = True

    update_project_json(project, mutate)
    return {"draft": str(project), "kind": kind, "name": meta.name, "material_id": effect["id"]}


def add_track_effect(
    root: Path, name: str, track_name: str, kind: str, effect_name: str,
    start: float, duration: float, *, params: list[float] | None = None,
) -> dict:
    """Add a catalogue effect segment to a dedicated effect track."""
    from pyJianYingDraft import trange
    from pyJianYingDraft.effect_segment import EffectSegment

    if kind not in {"scene", "character"}:
        raise ValueError("effect kind must be scene or character")
    _number("start", start, 0)
    _number("duration", duration)
    if duration <= 0:
        raise ValueError("duration must be greater than zero")
    catalog_kind = "video-effect" if kind == "scene" else "face-effect"
    meta = _catalog_type(catalog_kind).from_name(effect_name)
    if params is not None and len(params) > len(meta.value.params):
        raise ValueError("Too many effect parameters; use resources to inspect parameter order")
    for value in params or []:
        _number("effect parameter", value, 0, 100)
    # pyJianYingDraft treats numeric timerange values as microseconds.
    segment = EffectSegment(meta, trange(round(start * 1_000_000), round(duration * 1_000_000)), params)
    project = _project(root, name)

    def mutate(content: dict) -> None:
        track = _track(content, track_name)
        if track.get("type") != "effect":
            raise ValueError("track-effect requires an effect track")
        segments = track.setdefault("segments", [])
        target = segment.target_timerange.export_json()
        for existing in segments:
            current = existing.get("target_timerange", {})
            existing_start = int(current.get("start", 0))
            existing_end = existing_start + int(current.get("duration", 0))
            if start * 1_000_000 < existing_end and existing_start < (start + duration) * 1_000_000:
                raise ValueError("new effect overlaps an existing segment on this track")
        segments.append({**segment.export_json(), "target_timerange": target})
        segments.sort(key=lambda item: int(item.get("target_timerange", {}).get("start", 0)))
        materials = content.setdefault("materials", {})
        materials.setdefault("video_effects", []).append(segment.effect_inst.export_json())
        content["duration"] = max(int(content.get("duration", 0)), target["start"] + target["duration"])

    update_project_json(project, mutate)
    return {"draft": str(project), "kind": catalog_kind, "track": track_name,
            "name": meta.value.name, "material_id": segment.effect_inst.global_id,
            "start": start, "duration": duration}


def add_track_filter(
    root: Path, name: str, track_name: str, filter_name: str,
    start: float, duration: float, *, intensity: float = 100,
) -> dict:
    """Add a catalogue filter segment to a dedicated filter track."""
    from pyJianYingDraft import trange
    from pyJianYingDraft.effect_segment import FilterSegment

    _number("start", start, 0)
    _number("duration", duration)
    _number("intensity", intensity, 0, 100)
    if duration <= 0:
        raise ValueError("duration must be greater than zero")
    meta = _catalog_type("filter").from_name(filter_name)
    segment = FilterSegment(meta, trange(round(start * 1_000_000), round(duration * 1_000_000)), intensity / 100.0)
    project = _project(root, name)

    def mutate(content: dict) -> None:
        track = _track(content, track_name)
        if track.get("type") != "filter":
            raise ValueError("track-filter requires a filter track")
        segments = track.setdefault("segments", [])
        target = segment.target_timerange.export_json()
        for existing in segments:
            current = existing.get("target_timerange", {})
            existing_start = int(current.get("start", 0))
            existing_end = existing_start + int(current.get("duration", 0))
            if start * 1_000_000 < existing_end and existing_start < (start + duration) * 1_000_000:
                raise ValueError("new filter overlaps an existing segment on this track")
        segments.append({**segment.export_json(), "target_timerange": target, "enable_lut": True})
        segments.sort(key=lambda item: int(item.get("target_timerange", {}).get("start", 0)))
        materials = content.setdefault("materials", {})
        materials.setdefault("effects", []).append(segment.material.export_json())
        content["duration"] = max(int(content.get("duration", 0)), target["start"] + target["duration"])

    update_project_json(project, mutate)
    return {"draft": str(project), "kind": "filter", "track": track_name,
            "name": meta.value.name, "material_id": segment.material.global_id,
            "start": start, "duration": duration, "intensity": intensity}


def edit_track_effect(
    root: Path, name: str, track_name: str, segment_index: int, *,
    start: float | None = None, duration: float | None = None,
    intensity: float | None = None, params: dict[int, float] | None = None,
) -> dict:
    """Edit timing and parameters of a segment on a dedicated effect/filter track."""
    if start is None and duration is None and intensity is None and not params:
        raise ValueError("provide --start, --duration, --intensity, or --param")
    if start is not None:
        _number("start", start, 0)
    if duration is not None:
        _number("duration", duration)
        if duration <= 0:
            raise ValueError("duration must be greater than zero")
    if intensity is not None:
        _number("intensity", intensity, 0, 100)
    for index, value in (params or {}).items():
        if not isinstance(index, int) or index < 0:
            raise ValueError("effect parameter indices must be nonnegative integers")
        _number("effect parameter", value, 0, 100)
    project = _project(root, name)
    result: dict[str, Any] = {}

    def mutate(content: dict) -> None:
        track = _track(content, track_name)
        if track.get("type") not in {"effect", "filter"}:
            raise ValueError("track-effect-edit requires an effect or filter track")
        segment = _segment(content, track_name, segment_index)
        current = _range(segment, "target_timerange")
        new_start = round((start if start is not None else current["start"] / 1_000_000) * 1_000_000)
        new_duration = round((duration if duration is not None else current["duration"] / 1_000_000) * 1_000_000)
        for index, existing in enumerate(track.get("segments", [])):
            if index == segment_index:
                continue
            other = existing.get("target_timerange", {})
            other_start = int(other.get("start", 0))
            other_end = other_start + int(other.get("duration", 0))
            if new_start < other_end and other_start < new_start + new_duration:
                raise ValueError("updated segment overlaps another segment on this track")
        segment["target_timerange"] = {"start": new_start, "duration": new_duration}
        materials = content.setdefault("materials", {})
        material_id = segment.get("material_id")
        if track.get("type") == "filter":
            effects = materials.setdefault("effects", [])
            material = next((item for item in effects if item.get("id") == material_id and item.get("type") == "filter"), None)
            if material is None:
                raise ValueError("filter material for this segment was not found")
            if intensity is not None:
                material["value"] = intensity / 100.0
            if params:
                raise ValueError("filters use --intensity rather than --param")
            result.update(kind="filter", name=material.get("name"), material_id=material_id,
                          intensity=material.get("value", 1) * 100)
        else:
            effects = materials.setdefault("video_effects", [])
            material = next((item for item in effects if item.get("id") == material_id
                             and item.get("type") in {"video_effect", "face_effect"}), None)
            if material is None:
                raise ValueError("video effect material for this segment was not found")
            if intensity is not None:
                raise ValueError("intensity applies to filters; use --param for video effects")
            if params:
                adjust = material.get("adjust_params") or []
                for index, percent in params.items():
                    if index >= len(adjust):
                        raise ValueError(f"effect has no parameter {index}")
                    item = adjust[index]
                    low, high = float(item.get("min_value", 0)), float(item.get("max_value", 100))
                    item["value"] = low + (high - low) * percent / 100.0
            result.update(kind=material.get("type"), name=material.get("name"), material_id=material_id,
                          parameters=params or {})
        _recompute_duration(content)
        result.update(start=new_start / 1_000_000, duration=new_duration / 1_000_000)

    update_project_json(project, mutate)
    return {"draft": str(project), "track": track_name, "segment": segment_index, "updated": True, **result}


def remove_effect(root: Path, name: str, track_name: str, segment_index: int, material_id: str) -> Path:
    project = _project(root, name)

    def mutate(content: dict) -> None:
        track = _track(content, track_name)
        if track.get("type") in {"effect", "filter"}:
            segment = _segment(content, track_name, segment_index)
            if segment.get("material_id") != material_id:
                raise ValueError("The selected track segment does not use that effect material")
            track.setdefault("segments", []).pop(segment_index)
            materials = content.setdefault("materials", {})
            category = "effects" if track.get("type") == "filter" else "video_effects"
            materials[category] = [item for item in materials.get(category, []) if item.get("id") != material_id]
            _recompute_duration(content)
            return
        segment = _segment(content, track_name, segment_index)
        refs = segment.get("extra_material_refs", [])
        materials = content.get("materials", {})
        candidates = [item for category in ("effects", "video_effects")
                      for item in materials.get(category, []) if item.get("id") == material_id
                      and item.get("type") in {"filter", "video_effect", "face_effect", "mix_mode"}]
        if material_id not in refs or len(candidates) != 1:
            raise ValueError("The selected segment does not reference that filter/video effect")
        refs[:] = [ref for ref in refs if ref != material_id]
        still_used = any(s.get("material_id") == material_id or material_id in s.get("extra_material_refs", [])
                         for t in content.get("tracks", []) for s in t.get("segments", []))
        if not still_used:
            for category in ("effects", "video_effects"):
                if category in materials:
                    materials[category] = [item for item in materials[category] if item.get("id") != material_id]

    update_project_json(project, mutate)
    return project


def clear_segment_effects(root: Path, name: str, track_name: str, segment_index: int) -> Path:
    """Remove all attached filters, video effects, and blend modes from a segment."""
    project = _project(root, name)

    def mutate(content: dict) -> None:
        track = _track(content, track_name)
        if track.get("type") != "video":
            raise ValueError("Visual effects require a video track")
        segment = _segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        pools = ("effects", "video_effects")
        refs = segment.setdefault("extra_material_refs", [])
        removable = {item.get("id") for category in pools for item in materials.get(category, [])
                     if item.get("id") in refs and item.get("type") in {"filter", "video_effect", "face_effect", "mix_mode"}}
        if not removable:
            raise ValueError("The selected segment has no filter or video effect")
        refs[:] = [ref for ref in refs if ref not in removable]
        still_used = {ref for track_item in content.get("tracks", [])
                      for segment_item in track_item.get("segments", [])
                      for ref in segment_item.get("extra_material_refs", [])}
        for category in pools:
            materials[category] = [item for item in materials.get(category, [])
                                   if item.get("id") not in removable or item.get("id") in still_used]
        if not any(item.get("id") in refs and item.get("type") == "filter"
                   for item in materials.get("effects", [])):
            segment["enable_lut"] = False

    update_project_json(project, mutate)
    return project


def attach_mix_mode(root: Path, name: str, track_name: str, segment_index: int, mode_name: str) -> dict:
    """Set the blend mode of a video segment (e.g. 滤色 or 正片叠底)."""
    from pyJianYingDraft.video_segment import MixMode

    mode = _catalog_type("mix-mode").from_name(mode_name)
    project = _project(root, name)
    created_id = None

    def mutate(content: dict) -> None:
        nonlocal created_id
        if _track(content, track_name).get("type") != "video":
            raise ValueError("Mix modes require a video track")
        segment = _segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        effects = materials.setdefault("effects", [])
        refs = segment.setdefault("extra_material_refs", [])
        if any(item.get("id") in refs and item.get("type") == "mix_mode" for item in effects):
            raise ValueError("The selected segment already has a mix mode; remove-effect first")
        effect = MixMode(mode.value).export_json()
        created_id = effect["id"]
        effects.append(effect)
        refs.append(effect["id"])

    update_project_json(project, mutate)
    return {"draft": str(project), "kind": "mix-mode", "name": mode.value.name, "material_id": created_id}
