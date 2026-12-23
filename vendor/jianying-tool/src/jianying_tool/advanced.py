from __future__ import annotations

import copy
import math
import uuid
from pathlib import Path
from typing import Any

from .native_codec import resolve_jianying_version_dir, update_project_json
from .paths import cache_root
from .timeline import _project, _range, _segment, _track


def _number(name: str, value: float, low: float | None = None, high: float | None = None) -> None:
    if not math.isfinite(value) or (low is not None and value < low) or (high is not None and value > high):
        raise ValueError(f"Invalid {name}: {value}")


def _video_segment(content: dict[str, Any], track_name: str, index: int) -> dict[str, Any]:
    if _track(content, track_name).get("type") != "video":
        raise ValueError("This operation requires a video track")
    return _segment(content, track_name, index)


def _material(content: dict[str, Any], segment: dict[str, Any]) -> dict[str, Any]:
    material_id = segment.get("material_id")
    matches = [item for item in content.get("materials", {}).get("videos", []) if item.get("id") == material_id]
    if len(matches) != 1:
        raise ValueError(f"Video material '{material_id}' was not found")
    return matches[0]


def _unique_ref(segment: dict[str, Any], category: str, materials: dict[str, Any]) -> None:
    ids = {item.get("id") for item in (materials.get(category) or [])}
    if any(ref in ids for ref in segment.get("extra_material_refs", [])):
        raise ValueError(f"The selected segment already has a {category} resource")


def _mask_payload(mask: Any) -> dict[str, Any]:
    """Add the fields required by Jianying 11.x to the older mask exporter."""
    payload = mask.export_json()
    payload.update({
        "category": "video",
        "category_id": "jichu",
        "category_name": "基础",
        "is_old_version": False,
        "loader_work_space": "",
        "panel": "",
        "source_platform": 0,
        "track_segment": "",
    })
    payload["config"].setdefault("expansion", 0.0)
    # Jianying 11.4's own writer emits a compact common_mask object. Extra
    # legacy geometry/text keys make this version reject the material.
    payload["text_config"] = {"align_type": 15}
    payload["constant_material_id"] = str(uuid.uuid4()).upper()
    # IDs observed in a Jianying 11.4 UI-authored sample. The old catalogue
    # ID (6791700663249146381) is accepted by pyJianYingDraft but is removed
    # by the 11.4 draft validator.
    native_resource_ids = {"circle": "7356934080102928946"}
    native_id = native_resource_ids.get(str(getattr(mask.mask_meta, "resource_type", "")).lower())
    if native_id:
        payload["resource_id"] = native_id
    if str(getattr(mask.mask_meta, "resource_type", "")).lower() == "circle":
        payload["config"] = {"width": mask.width, "height": mask.height}
        for key in ("platform", "position_info", "is_old_version", "loader_work_space",
                    "panel", "source_platform", "track_segment"):
            payload.pop(key, None)
    # 11.x validates the local AmazingFeature asset path when it resolves a
    # mask. Older exports omitted this path, causing the material to be
    # silently discarded on the next app save.
    try:
        import json
        cache = cache_root() / "effect"
        wanted = str(getattr(mask.mask_meta, "resource_type", "") or getattr(mask.mask_meta, "name", "")).lower()
        wanted = {"line": "linear", "geometric_shape": "star"}.get(wanted, wanted)
        if cache.is_dir() and wanted:
            for config in cache.glob("*/*/config.json"):
                try:
                    info = json.loads(config.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if str(info.get("name", "")).lower() == wanted:
                    payload["path"] = config.parent.as_posix()
                    break
    except OSError:
        pass
    return payload


def _mask_category(content: dict[str, Any]) -> str:
    """Select the mask pool used by the installed Jianying generation."""
    platform = content.get("last_modified_platform") or content.get("platform") or {}
    version = str(platform.get("app_version", "")) if isinstance(platform, dict) else ""
    try:
        major = int(version.split(".", 1)[0])
    except (ValueError, IndexError):
        major = 0
    if major >= 10:
        return "common_mask"
    # CLI-created drafts carry the historical 5.9 template marker until the
    # first app save. Prefer the installed Jianying generation in that case.
    try:
        installed_major = int(resolve_jianying_version_dir().name.split(".", 1)[0])
    except Exception:
        installed_major = 0
    if installed_major >= 10 and isinstance(platform, dict) and platform.get("app_source") == "lv":
        return "common_mask"
    materials = content.get("materials", {})
    if materials.get("common_mask"):
        return "common_mask"
    if materials.get("common_masks"):
        return "common_masks"
    return "masks"


def attach_animation(
    root: Path, name: str, track_name: str, segment_index: int, animation_kind: str, animation_name: str,
    duration: float | None = None,
) -> dict[str, Any]:
    from pyJianYingDraft.animation import SegmentAnimations, VideoAnimation
    from pyJianYingDraft.metadata import GroupAnimationType, IntroType, OutroType

    classes = {"in": IntroType, "out": OutroType, "group": GroupAnimationType}
    if animation_kind not in classes:
        raise ValueError("animation kind must be in, out, or group")
    animation_type = classes[animation_kind].from_name(animation_name)
    project = _project(root, name)
    created_id = None

    def mutate(content: dict[str, Any]) -> None:
        nonlocal created_id
        segment = _video_segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        # Every segment carries an empty sticker_animation placeholder because
        # Jianying requires the reference to exist at all, so only a populated
        # one actually means "this segment already has an animation".
        by_id = {item.get("id"): item
                 for item in (materials.get("material_animations") or [])}
        if any(by_id.get(ref, {}).get("animations")
               for ref in segment.get("extra_material_refs", [])):
            raise ValueError("The selected segment already has a material_animations resource")
        target_duration = _range(segment, "target_timerange")["duration"]
        duration_us = round((duration if duration is not None else animation_type.value.duration / 1_000_000) * 1_000_000)
        if duration_us <= 0 or duration_us > target_duration:
            raise ValueError("animation duration must be within the selected segment")
        start = target_duration - duration_us if animation_kind == "out" else 0
        animations = SegmentAnimations()
        animations.add_animation(VideoAnimation(animation_type, start, duration_us))
        exported = animations.export_json()
        created_id = exported["id"]
        materials.setdefault("material_animations", []).append(exported)
        segment.setdefault("extra_material_refs", []).append(exported["id"])

    update_project_json(project, mutate)
    return {"draft": str(project), "kind": animation_kind, "name": animation_type.value.title, "material_id": created_id}


def attach_text_animation(
    root: Path, name: str, track_name: str, segment_index: int, animation_kind: str,
    animation_name: str, duration: float | None = None,
) -> dict[str, Any]:
    """Attach a Jianying text intro, outro, or loop animation to a title/subtitle."""
    from pyJianYingDraft.animation import SegmentAnimations, Text_animation
    from pyJianYingDraft.metadata import TextIntro, TextLoopAnim, TextOutro

    classes = {"in": TextIntro, "out": TextOutro, "loop": TextLoopAnim}
    if animation_kind not in classes:
        raise ValueError("text animation kind must be in, out, or loop")
    if duration is not None:
        if animation_kind == "loop":
            raise ValueError("Loop duration is automatic; omit --duration")
        _number("animation duration", duration, 0.000001)
    animation_type = classes[animation_kind].from_name(animation_name)
    project = _project(root, name)
    created_id = None

    def mutate(content: dict[str, Any]) -> None:
        nonlocal created_id
        track = _track(content, track_name)
        if track.get("type") not in {"text", "subtitle"}:
            raise ValueError("Text animations require a text or subtitle track")
        segment = _segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        if not any(item.get("id") == segment.get("material_id") for item in materials.get("texts", [])):
            raise ValueError("The selected segment has no text material")
        refs = segment.setdefault("extra_material_refs", [])
        pool = materials.setdefault("material_animations", [])
        matches = [item for item in pool if item.get("id") in refs]
        if len(matches) > 1:
            raise ValueError("Multiple animation materials are linked to this segment")
        existing = matches[0] if matches else None
        exported = copy.deepcopy(existing) if existing else SegmentAnimations().export_json()
        items = exported.setdefault("animations", [])
        if any(item.get("type") not in classes or item.get("material_type") != "sticker" for item in items):
            raise ValueError("The segment contains an unsupported animation; remove it before adding text animations")
        if len({item["type"] for item in items}) != len(items):
            raise ValueError("The segment contains duplicate animation kinds")
        if any(item["type"] == animation_kind for item in items):
            raise ValueError(f"The segment already has a text {animation_kind} animation")
        target_duration = _range(segment, "target_timerange")["duration"]
        duration_us = round(duration * 1_000_000) if duration is not None else animation_type.value.duration
        items.append(Text_animation(animation_type, 0, duration_us).export_json())
        by_kind = {item["type"]: item for item in items}
        for kind in ("in", "out"):
            if kind in by_kind and not 0 < by_kind[kind].get("duration", 0) <= target_duration:
                raise ValueError("animation duration must be within the selected segment")
        intro_us = by_kind.get("in", {}).get("duration", 0)
        outro_us = by_kind.get("out", {}).get("duration", 0)
        remaining_us = target_duration - intro_us - outro_us
        if remaining_us < 0 or ("loop" in by_kind and remaining_us <= 0):
            raise ValueError("Intro and outro overlap or leave no time for the loop animation")
        if "in" in by_kind:
            by_kind["in"]["start"] = 0
        if "out" in by_kind:
            by_kind["out"]["start"] = target_duration - outro_us
        if "loop" in by_kind:
            by_kind["loop"].update(start=intro_us, duration=remaining_us)
        exported["animations"] = [by_kind[kind] for kind in ("in", "loop", "out") if kind in by_kind]
        if existing and any(existing["id"] in other.get("extra_material_refs", [])
                            for item in content.get("tracks", []) for other in item.get("segments", [])
                            if other is not segment):
            # Duplicated subtitles can share animation materials. Editing one
            # must not change the animation timing of the others.
            exported["id"] = uuid.uuid4().hex
            refs[:] = [exported["id"] if ref == existing["id"] else ref for ref in refs]
            pool.append(exported)
        elif existing:
            pool[pool.index(existing)] = exported
        else:
            pool.append(exported)
            refs.append(exported["id"])
        created_id = exported["id"]

    update_project_json(project, mutate)
    return {"draft": str(project), "kind": animation_kind, "name": animation_type.value.title, "material_id": created_id}


def add_mask(
    root: Path, name: str, track_name: str, segment_index: int, mask_name: str, *,
    center_x: float = 0, center_y: float = 0, size: float = 0.5, rotation: float = 0,
    feather: float = 0, invert: bool = False, rect_width: float | None = None,
    round_corner: float | None = None, expansion: float = 0,
) -> dict[str, Any]:
    from pyJianYingDraft.video_segment import Mask
    from pyJianYingDraft.metadata import MaskType

    _number("size", size, 0.0001)
    _number("feather", feather, 0, 100)
    _number("expansion", expansion, -100, 100)
    _number("rotation", rotation)
    _number("center-x", center_x)
    _number("center-y", center_y)
    if rect_width is not None:
        _number("rect-width", rect_width, 0.0001)
    if round_corner is not None:
        _number("round-corner", round_corner, 0, 100)
    mask_type = MaskType.from_name(mask_name)
    project = _project(root, name)
    created_id = None

    def mutate(content: dict[str, Any]) -> None:
        nonlocal created_id
        segment = _video_segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        # A segment may reference at most one mask regardless of which
        # versioned material pool contains it.
        mask_ids = {
            item.get("id")
            for pool in ("masks", "common_masks", "common_mask")
            for item in (materials.get(pool) or [])
        }
        if any(ref in mask_ids for ref in segment.get("extra_material_refs", [])):
            raise ValueError("The selected segment already has a mask resource")
        material = _material(content, segment)
        width, height = int(material.get("width") or 0), int(material.get("height") or 0)
        if width <= 0 or height <= 0:
            raise ValueError("Video material has no dimensions needed for a mask")
        if rect_width is not None and mask_type.name != "矩形":
            raise ValueError("rect-width is only valid for the 矩形 mask")
        actual_rect_width = rect_width if rect_width is not None else (size if mask_type.name == "矩形" else None)
        aspect = mask_type.value.default_aspect_ratio
        width_ratio = actual_rect_width or size * height * aspect / width
        mask = Mask(mask_type.value, center_x / (width / 2), center_y / (height / 2),
                    width_ratio, size, aspect, rotation, invert, feather / 100, (round_corner or 0) / 100)
        exported = _mask_payload(mask)
        if "expansion" in exported.get("config", {}):
            exported["config"]["expansion"] = expansion / 100
        created_id = exported["id"]
        # Jianying 9.6+ moved the mask pool to ``common_masks``.  Older
        # drafts retain the legacy ``masks`` pool; write exactly one variant
        # because the app reads one field and silently drops the others.
        materials.setdefault(_mask_category(content), []).append(exported)
        segment.setdefault("extra_material_refs", []).append(exported["id"])
        segment["enable_video_mask"] = True

    update_project_json(project, mutate)
    return {"draft": str(project), "mask": mask_type.value.name, "material_id": created_id}


def edit_mask(
    root: Path, name: str, track_name: str, segment_index: int, *,
    center_x: float | None = None, center_y: float | None = None, size: float | None = None,
    rotation: float | None = None, feather: float | None = None, invert: bool | None = None,
    rect_width: float | None = None, round_corner: float | None = None,
    expansion: float | None = None,
) -> dict[str, Any]:
    """Edit geometry of the mask already attached to a video segment."""
    values = {"center-x": center_x, "center-y": center_y, "size": size, "rotation": rotation,
              "feather": feather, "rect-width": rect_width, "round-corner": round_corner,
              "expansion": expansion}
    if all(value is None for value in values.values()) and invert is None:
        raise ValueError("provide at least one mask property to edit")
    _number("center-x", center_x, -1, 1) if center_x is not None else None
    _number("center-y", center_y, -1, 1) if center_y is not None else None
    _number("size", size, 0.0001) if size is not None else None
    _number("rotation", rotation) if rotation is not None else None
    _number("feather", feather, 0, 100) if feather is not None else None
    _number("rect-width", rect_width, 0.0001) if rect_width is not None else None
    _number("round-corner", round_corner, 0, 100) if round_corner is not None else None
    _number("expansion", expansion, -100, 100) if expansion is not None else None
    project = _project(root, name)
    changed_id = None

    def mutate(content: dict[str, Any]) -> None:
        nonlocal changed_id
        segment = _video_segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        pools = [(pool, item) for pool in ("masks", "common_masks", "common_mask")
                 for item in (materials.get(pool) or []) if isinstance(item, dict)]
        refs = segment.get("extra_material_refs", []) or []
        matches = [(pool, item) for pool, item in pools if item.get("id") in refs]
        if len(matches) != 1:
            raise ValueError("The selected segment does not reference exactly one mask")
        pool_name, original = matches[0]
        updated = copy.deepcopy(original)
        config = updated.setdefault("config", {})
        resource_type = str(updated.get("resource_type", "")).lower()
        unsupported = []
        requested = {"centerX": center_x, "centerY": center_y, "rotation": rotation,
                     "feather": feather, "invert": invert, "roundCorner": round_corner}
        requested["expansion"] = expansion
        for key, value in requested.items():
            if value is None:
                continue
            if key not in config:
                unsupported.append(key)
                continue
            config[key] = value / 100 if key in {"feather", "roundCorner", "expansion"} else bool(value) if key == "invert" else value
        if unsupported:
            raise ValueError("This saved Jianying version does not store these mask controls: " + ", ".join(unsupported))
        if size is not None:
            if "height" not in config:
                raise ValueError("This saved mask has no editable size field")
            old_height = float(config.get("height") or 0)
            old_width = float(config.get("width") or 0)
            config["height"] = size
            if old_height > 0 and old_width > 0:
                config["width"] = old_width * size / old_height
        if rect_width is not None:
            if resource_type != "rectangle" and updated.get("name") != "矩形":
                raise ValueError("rect-width is only valid for the 矩形 mask")
            if "width" not in config:
                raise ValueError("This saved mask has no editable width field")
            config["width"] = rect_width
        if any(value is not None for value in (center_x, center_y, size, rotation, feather, invert, rect_width, round_corner, expansion)):
            updated["config"] = config
        if any(original.get("id") in (other.get("extra_material_refs") or [])
               for track in content.get("tracks", []) for other in track.get("segments", []) if other is not segment):
            updated["id"] = uuid.uuid4().hex
            refs[:] = [updated["id"] if ref == original.get("id") else ref for ref in refs]
            materials[pool_name].append(updated)
            changed_id = updated["id"]
        else:
            for index, item in enumerate(materials.get(pool_name, [])):
                if item.get("id") == original.get("id"):
                    materials[pool_name][index] = updated
                    break
            changed_id = original.get("id")
        segment["enable_video_mask"] = True

    update_project_json(project, mutate)
    return {"draft": str(project), "material_id": changed_id, "updated": True}


def add_chroma(
    root: Path, name: str, track_name: str, segment_index: int, color: str, *,
    intensity: float = 20, shadow: float = 0, edge_smooth: float = 0, spill: float = 0,
) -> dict[str, Any]:
    from pyJianYingDraft.video_segment import Chroma

    for key, value in (("intensity", intensity), ("shadow", shadow), ("edge-smooth", edge_smooth), ("spill", spill)):
        _number(key, value, 0, 100)
    if len(color) != 9 or not color.startswith("#"):
        raise ValueError("color must use #RRGGBBAA format")
    project = _project(root, name)
    created_id = None

    def mutate(content: dict[str, Any]) -> None:
        nonlocal created_id
        segment = _video_segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        _unique_ref(segment, "chromas", materials)
        chroma = Chroma(color, intensity / 100, shadow / 100, edge_smooth / 100, spill / 100).export_json()
        created_id = chroma["id"]
        materials.setdefault("chromas", []).append(chroma)
        segment.setdefault("extra_material_refs", []).append(chroma["id"])

    update_project_json(project, mutate)
    return {"draft": str(project), "chroma_color": color, "material_id": created_id}


def add_background(
    root: Path, name: str, track_name: str, segment_index: int, fill_type: str, *,
    blur: float = 0.0625, color: str = "#00000000",
) -> dict[str, Any]:
    from pyJianYingDraft.video_segment import BackgroundFilling

    if fill_type not in {"blur", "color"}:
        raise ValueError("background fill type must be blur or color")
    _number("blur", blur, 0, 1)
    if len(color) != 9 or not color.startswith("#"):
        raise ValueError("color must use #RRGGBBAA format")
    project = _project(root, name)
    created_id = None

    def mutate(content: dict[str, Any]) -> None:
        nonlocal created_id
        segment = _video_segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        fill = BackgroundFilling("canvas_blur" if fill_type == "blur" else "canvas_color", blur, color).export_json()
        canvases = materials.setdefault("canvases", [])
        canvas_ids = {item.get("id") for item in canvases}
        existing_id = next((ref for ref in segment.get("extra_material_refs", []) if ref in canvas_ids), None)
        if existing_id:
            fill["id"] = existing_id
            for index, item in enumerate(canvases):
                if item.get("id") == existing_id:
                    canvases[index] = fill
                    break
        else:
            canvases.append(fill)
            segment.setdefault("extra_material_refs", []).append(fill["id"])
        created_id = fill["id"]

    update_project_json(project, mutate)
    return {"draft": str(project), "background": fill_type, "material_id": created_id}


def set_project_settings(
    root: Path, name: str, *, width: int | None = None, height: int | None = None,
    ratio: str | None = None, fps: float | None = None,
) -> dict[str, Any]:
    """Update the canvas dimensions/aspect ratio and frame rate of a draft."""
    if width is None and height is None and ratio is None and fps is None:
        raise ValueError("Provide at least one project setting")
    for key, value in (("width", width), ("height", height)):
        if value is not None and (isinstance(value, bool) or value <= 0 or value > 16384):
            raise ValueError(f"{key} must be an integer from 1 to 16384")
    if fps is not None:
        _number("fps", fps, 1, 120)
    if ratio is not None:
        ratio = ratio.strip()
        if not ratio or len(ratio) > 32:
            raise ValueError("ratio must be a non-empty aspect-ratio string")
    project = _project(root, name)
    result: dict[str, Any] = {"draft": str(project), "updated": True}

    def mutate(content: dict[str, Any]) -> None:
        canvas = content.setdefault("canvas_config", {})
        if not isinstance(canvas, dict):
            canvas = content["canvas_config"] = {}
        if width is not None:
            canvas["width"] = int(width)
        if height is not None:
            canvas["height"] = int(height)
        if ratio is not None:
            canvas["ratio"] = ratio
        if fps is not None:
            content["fps"] = float(fps) if not float(fps).is_integer() else int(fps)

    update_project_json(project, mutate)
    if width is not None:
        result["width"] = int(width)
    if height is not None:
        result["height"] = int(height)
    if ratio is not None:
        result["ratio"] = ratio
    if fps is not None:
        result["fps"] = fps
    return result


def remove_resource(root: Path, name: str, track_name: str, segment_index: int, material_id: str) -> Path:
    project = _project(root, name)
    categories = ("material_animations", "masks", "common_masks", "common_mask", "chromas", "canvases")

    def mutate(content: dict[str, Any]) -> None:
        segment = _segment(content, track_name, segment_index)
        refs = segment.get("extra_material_refs", [])
        found = [(category, item) for category in categories for item in content.get("materials", {}).get(category, [])
                 if item.get("id") == material_id]
        if material_id not in refs or not found:
            raise ValueError("The selected segment does not reference this animation/mask/chroma/background")
        refs[:] = [ref for ref in refs if ref != material_id]
        category = found[0][0]
        materials = content.setdefault("materials", {})
        if not any(material_id in s.get("extra_material_refs", [])
                   for t in content.get("tracks", []) for s in t.get("segments", [])):
            for pool in categories:
                materials[pool] = [item for item in materials.get(pool, []) if item.get("id") != material_id]

    update_project_json(project, mutate)
    return project


def clear_segment_animations(root: Path, name: str, track_name: str, segment_index: int) -> Path:
    """Remove every animation attached to one segment and clean unused materials."""
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        segment = _segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        pool = materials.get("material_animations", [])
        animation_ids = {item.get("id") for item in pool if item.get("id")}
        refs = segment.setdefault("extra_material_refs", [])
        removed = {ref for ref in refs if ref in animation_ids}
        if not removed:
            raise ValueError("The selected segment has no animation")
        refs[:] = [ref for ref in refs if ref not in removed]
        still_used = {ref for track in content.get("tracks", [])
                      for item in track.get("segments", [])
                      for ref in item.get("extra_material_refs", [])}
        materials["material_animations"] = [item for item in pool
                                               if item.get("id") not in removed or item.get("id") in still_used]

    update_project_json(project, mutate)
    return project
