from __future__ import annotations

import json
import math
import copy
import uuid
from pathlib import Path
from typing import Any

from .native_codec import update_project_json
from .paths import cache_root
from .timeline import _project, _segment, _track


def append_text_segment(
    root: Path, name: str, text: str, *, track_name: str = "text",
    target_start: float = 0, duration: float = 3.0, color: str = "#FFFFFF",
    size: float = 8.0, opacity: float = 1.0, bold: bool = False,
    italic: bool = False, x: float = 0.0, y: float = 0.0,
    align: int = 0, vertical: bool = False,
    stroke_color: str | None = None, stroke_width: float | None = None,
    stroke_opacity: float = 1.0, background_color: str | None = None,
    background_opacity: float = 1.0, background_round: float = 0.0,
    shadow_color: str | None = None, shadow_opacity: float = 1.0,
    shadow_diffuse: float = 15.0, shadow_distance: float = 5.0,
    shadow_angle: float = -45.0,
) -> Path:
    """Add a styled text segment to a text/subtitle track."""
    import pyJianYingDraft as draft
    from pyJianYingDraft.text_segment import (TextBackground, TextBorder, TextSegment,
                                              TextShadow, TextStyle)

    if not isinstance(text, str) or not text:
        raise ValueError("text must be a non-empty string")
    for label, value in (("target-start", target_start), ("duration", duration),
                         ("size", size), ("opacity", opacity), ("x", x), ("y", y)):
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{label} must be finite")
    if target_start < 0 or duration <= 0:
        raise ValueError("target-start must be nonnegative and duration must be greater than zero")
    if size <= 0:
        raise ValueError("size must be greater than zero")
    if not 0 <= opacity <= 1:
        raise ValueError("opacity must be between 0 and 1")
    if isinstance(align, bool) or align not in {0, 1, 2}:
        raise ValueError("align must be 0 (left), 1 (center), or 2 (right)")
    stroke_rgb = _rgb(stroke_color, "stroke-color") if stroke_color is not None else None
    if stroke_width is not None and (not math.isfinite(stroke_width) or not 0 <= stroke_width <= 100):
        raise ValueError("stroke-width must be between 0 and 100")
    if not 0 <= stroke_opacity <= 1:
        raise ValueError("stroke-opacity must be between 0 and 1")
    background_rgb = None
    if background_color is not None:
        _rgb(background_color, "background-color")
        background_rgb = background_color.upper()
    if not 0 <= background_opacity <= 1:
        raise ValueError("background-opacity must be between 0 and 1")
    if not 0 <= background_round <= 1:
        raise ValueError("background-round must be between 0 and 1")
    shadow_rgb = _rgb(shadow_color, "shadow-color") if shadow_color is not None else None
    if not 0 <= shadow_opacity <= 1:
        raise ValueError("shadow-opacity must be between 0 and 1")
    if not 0 <= shadow_diffuse <= 100:
        raise ValueError("shadow-diffuse must be between 0 and 100")
    if not 0 <= shadow_distance <= 100:
        raise ValueError("shadow-distance must be between 0 and 100")
    if not -180 <= shadow_angle <= 180:
        raise ValueError("shadow-angle must be between -180 and 180")
    rgb = _rgb(color, "color")
    project = _project(root, name)
    start_us = round(target_start * 1_000_000)
    duration_us = round(duration * 1_000_000)

    style = TextStyle(size=size, color=tuple(rgb), alpha=opacity, bold=bold, italic=italic,
                      align=align, vertical=vertical)
    border = TextBorder(alpha=stroke_opacity, color=tuple(stroke_rgb or [0, 0, 0]),
                        width=stroke_width or 0) if stroke_color is not None or stroke_width is not None else None
    background = TextBackground(color=background_rgb, alpha=background_opacity,
                                round_radius=background_round) if background_rgb is not None else None
    shadow = TextShadow(alpha=shadow_opacity, color=tuple(shadow_rgb or [0, 0, 0]),
                        diffuse=shadow_diffuse, distance=shadow_distance,
                        angle=shadow_angle) if shadow_color is not None else None
    segment = TextSegment(text, draft.trange(start_us, duration_us), style=style,
                          border=border, background=background, shadow=shadow)
    material = segment.export_material()
    exported = segment.export_json()
    # Current Jianying text segments do not need a speed material. Some
    # reference-library versions still emit a generated speed id here.
    exported["extra_material_refs"] = []

    def mutate(content: dict[str, Any]) -> None:
        tracks = content.setdefault("tracks", [])
        matches = [track for track in tracks if track.get("name") == track_name]
        if len(matches) > 1:
            raise ValueError(f"Multiple tracks named '{track_name}'")
        if matches:
            track = matches[0]
            if track.get("type") not in {"text", "subtitle"}:
                raise ValueError("append-text requires a text or subtitle track")
        else:
            track = {"attribute": 0, "flag": 0, "id": uuid.uuid4().hex,
                     "type": "text", "segments": [], "name": track_name,
                     "is_default_name": False, "jianying_tool_track": True}
            tracks.append(track)
        segments = track.setdefault("segments", [])
        for existing in segments:
            current = existing.get("target_timerange") or {}
            existing_start = int(current.get("start", 0))
            existing_duration = int(current.get("duration", 0))
            if start_us < existing_start + existing_duration and existing_start < start_us + duration_us:
                raise ValueError("Text overlaps an existing segment on this track; choose another time or track")
        exported["render_index"] = tracks.index(track)
        exported.setdefault("clip", {}).setdefault("transform", {}).update(x=x, y=y)
        segments.append(copy.deepcopy(exported))
        segments.sort(key=lambda item: int((item.get("target_timerange") or {}).get("start", 0)))
        content.setdefault("materials", {}).setdefault("texts", []).append(copy.deepcopy(material))
        content["duration"] = max(int(content.get("duration", 0)), start_us + duration_us)

    update_project_json(project, mutate)
    return project


def _rgb(color: str, field: str) -> list[float]:
    if len(color) != 7 or not color.startswith("#"):
        raise ValueError(f"{field} must use #RRGGBB format")
    try:
        return [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    except ValueError as exc:
        raise ValueError(f"{field} must use #RRGGBB format") from exc


def style_text_segment(
    root: Path, name: str, track_name: str, segment_index: int, *,
    color: str | None = None, size: float | None = None, opacity: float | None = None,
    bold: bool | None = None, italic: bool | None = None, underline: bool | None = None,
    x: float | None = None, y: float | None = None,
    stroke_color: str | None = None, stroke_width: float | None = None,
    stroke_opacity: float | None = None, no_stroke: bool = False,
    background_color: str | None = None, background_opacity: float | None = None,
    background_round: float | None = None, background_height: float | None = None,
    background_width: float | None = None, background_x: float | None = None,
    background_y: float | None = None, no_background: bool = False,
    shadow_color: str | None = None, shadow_opacity: float | None = None,
    shadow_diffuse: float | None = None, shadow_distance: float | None = None,
    shadow_angle: float | None = None, no_shadow: bool = False,
) -> Path:
    rgb = _rgb(color, "color") if color is not None else None
    stroke_rgb = _rgb(stroke_color, "stroke-color") if stroke_color is not None else None
    shadow_rgb = _rgb(shadow_color, "shadow-color") if shadow_color is not None else None
    if background_color is not None:
        if len(background_color) != 7 or not background_color.startswith("#"):
            raise ValueError("background-color must use #RRGGBB format; use --background-opacity for alpha")
        try:
            int(background_color[1:], 16)
        except ValueError as exc:
            raise ValueError("background-color must use #RRGGBB format") from exc
    if size is not None and size <= 0:
        raise ValueError("size must be greater than zero")
    if opacity is not None and not 0 <= opacity <= 1:
        raise ValueError("opacity must be between 0 and 1")
    for key, value, low, high in (
        ("stroke-width", stroke_width, 0, 100), ("stroke-opacity", stroke_opacity, 0, 1),
        ("background-opacity", background_opacity, 0, 1), ("background-round", background_round, 0, 1),
        ("background-height", background_height, 0, 1), ("background-width", background_width, 0, 1),
        ("background-x", background_x, -1, 1), ("background-y", background_y, -1, 1),
        ("shadow-opacity", shadow_opacity, 0, 1), ("shadow-diffuse", shadow_diffuse, 0, 100),
        ("shadow-distance", shadow_distance, 0, 100), ("shadow-angle", shadow_angle, -180, 180),
    ):
        if value is not None and (not math.isfinite(value) or not low <= value <= high):
            raise ValueError(f"{key} must be between {low} and {high}")
    if no_stroke and any(value is not None for value in (stroke_color, stroke_width, stroke_opacity)):
        raise ValueError("--no-stroke cannot be combined with stroke options")
    if no_background and any(value is not None for value in (background_color, background_opacity, background_round, background_height, background_width, background_x, background_y)):
        raise ValueError("--no-background cannot be combined with background options")
    if no_shadow and any(value is not None for value in (shadow_color, shadow_opacity, shadow_diffuse, shadow_distance, shadow_angle)):
        raise ValueError("--no-shadow cannot be combined with shadow options")
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track.get("type") not in {"text", "subtitle"}:
            raise ValueError("text-style requires a text or subtitle track")
        segment = _segment(content, track_name, segment_index)
        material_id = segment.get("material_id")
        texts = content.get("materials", {}).get("texts", [])
        material = next((item for item in texts if item.get("id") == material_id), None)
        if material is None:
            raise ValueError("Text material was not found")
        raw = material.get("content", "{}")
        try:
            body = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Text material content is not valid JSON") from exc
        styles = body.setdefault("styles", [])
        if not styles:
            styles.append({"fill": {"alpha": 1.0, "content": {"render_type": "solid", "solid": {"alpha": 1.0, "color": [1, 1, 1]}}}})
        style = styles[0]
        if color is not None:
            fill = style.setdefault("fill", {})
            fc = fill.setdefault("content", {}).setdefault("solid", {})
            fc["color"] = rgb
        if size is not None:
            style["size"] = size
        if bold is not None:
            style["bold"] = bold
        if italic is not None:
            style["italic"] = italic
        if underline is not None:
            style["underline"] = underline
        if opacity is not None:
            style.setdefault("fill", {})["alpha"] = opacity
            style.setdefault("fill", {}).setdefault("content", {}).setdefault("solid", {})["alpha"] = opacity
        if no_stroke:
            style["strokes"] = []
        elif any(value is not None for value in (stroke_color, stroke_width, stroke_opacity)):
            strokes = style.setdefault("strokes", [])
            stroke = strokes[0] if strokes else {"content": {"solid": {"alpha": 1.0, "color": [0.0, 0.0, 0.0]}}, "width": 0.08}
            strokes[:] = [stroke]
            solid = stroke.setdefault("content", {}).setdefault("solid", {})
            if stroke_rgb is not None: solid["color"] = stroke_rgb
            if stroke_opacity is not None: solid["alpha"] = stroke_opacity
            if stroke_width is not None: stroke["width"] = stroke_width / 100 * 0.2
        if no_shadow:
            style["shadows"] = []
        elif any(value is not None for value in (shadow_color, shadow_opacity, shadow_diffuse, shadow_distance, shadow_angle)):
            shadows = style.setdefault("shadows", [])
            shadow = shadows[0] if shadows else {"diffuse": 0.025, "alpha": 1.0, "distance": 5.0, "angle": -45.0, "content": {"solid": {"color": [0.0, 0.0, 0.0]}}}
            shadows[:] = [shadow]
            if shadow_rgb is not None: shadow.setdefault("content", {}).setdefault("solid", {})["color"] = shadow_rgb
            if shadow_opacity is not None: shadow["alpha"] = shadow_opacity
            if shadow_diffuse is not None: shadow["diffuse"] = shadow_diffuse / 100 / 6
            if shadow_distance is not None: shadow["distance"] = shadow_distance
            if shadow_angle is not None: shadow["angle"] = shadow_angle
        if no_background:
            for key in ("background_style", "background_color", "background_alpha", "background_round_radius",
                        "background_height", "background_width", "background_horizontal_offset", "background_vertical_offset"):
                material.pop(key, None)
        elif any(value is not None for value in (background_color, background_opacity, background_round, background_height, background_width, background_x, background_y)):
            material.setdefault("background_style", 1)
            if background_color is not None: material["background_color"] = background_color
            if background_opacity is not None: material["background_alpha"] = background_opacity
            if background_round is not None: material["background_round_radius"] = background_round
            if background_height is not None: material["background_height"] = background_height
            if background_width is not None: material["background_width"] = background_width
            if background_x is not None: material["background_horizontal_offset"] = background_x
            if background_y is not None: material["background_vertical_offset"] = background_y
        material["content"] = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        if x is not None or y is not None:
            transform = segment.setdefault("clip", {}).setdefault("transform", {})
            if x is not None: transform["x"] = x
            if y is not None: transform["y"] = y

    update_project_json(project, mutate)
    return project


def set_text_segment(root: Path, name: str, track_name: str, segment_index: int, text: str) -> Path:
    """Replace a subtitle/title's text while preserving all visual styling."""
    if not isinstance(text, str) or not text:
        raise ValueError("text must be a non-empty string")
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track.get("type") not in {"text", "subtitle"}:
            raise ValueError("set-text requires a text or subtitle track")
        segment = _segment(content, track_name, segment_index)
        material = next((item for item in content.get("materials", {}).get("texts", [])
                         if item.get("id") == segment.get("material_id")), None)
        if material is None:
            raise ValueError("Text material was not found")
        raw = material.get("content", "{}")
        try:
            body = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Text material content is not valid JSON") from exc
        old_text = body.get("text", "")
        body["text"] = text
        old_len, new_len = len(old_text), len(text)
        for style in body.get("styles", []):
            span = style.get("range")
            if not isinstance(span, list) or len(span) != 2:
                continue
            start, end = int(span[0]), int(span[1])
            if start == 0 and end == old_len:
                style["range"] = [0, new_len]
            else:
                style["range"] = [min(start, new_len), min(max(start, end), new_len)]
        material["content"] = json.dumps(body, ensure_ascii=False, separators=(",", ":"))

    update_project_json(project, mutate)
    return project


def attach_text_decoration(
    root: Path, name: str, track_name: str, segment_index: int, kind: str,
    effect_id: str, resource_id: str | None = None,
) -> dict[str, Any]:
    """Attach a Jianying text bubble or text effect to one text segment."""
    if kind not in {"bubble", "effect"}:
        raise ValueError("kind must be bubble or effect")
    effect_id = effect_id.strip()
    if not effect_id:
        raise ValueError("effect-id cannot be empty")
    resource_id = (resource_id or effect_id).strip()
    if not resource_id:
        raise ValueError("resource-id cannot be empty")
    project = _project(root, name)
    created_id = None

    def mutate(content: dict[str, Any]) -> None:
        nonlocal created_id
        track = _track(content, track_name)
        if track.get("type") not in {"text", "subtitle"}:
            raise ValueError("text decoration requires a text or subtitle track")
        segment = _segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        effects = materials.setdefault("effects", [])
        refs = segment.setdefault("extra_material_refs", [])
        existing = [item for item in effects if isinstance(item, dict) and item.get("id") in refs
                    and item.get("type") in {"text_shape", "text_effect"}]
        if existing:
            raise ValueError("The selected text segment already has a text bubble/effect")
        created_id = uuid.uuid4().hex
        payload = {
            "apply_target_type": 0,
            "effect_id": effect_id,
            "id": created_id,
            "resource_id": resource_id,
            "type": "text_shape" if kind == "bubble" else "text_effect",
            "value": 1.0,
        }
        # Jianying 11.x validates the local cached resource path.  When the
        # user supplies an ID that has already been downloaded, reuse its
        # cache directory so the app can resolve the decoration after save.
        effect_cache = cache_root() / "effect" / effect_id
        if effect_cache.is_dir():
            candidates = sorted((item for item in effect_cache.iterdir() if item.is_dir()), key=lambda item: item.name)
            if candidates:
                payload["path"] = candidates[-1].as_posix()
        payload["source_platform"] = 1
        if kind == "bubble":
            payload["category_id"] = "bubble"
        effects.append(payload)
        refs.append(created_id)

    update_project_json(project, mutate)
    return {"draft": str(project), "kind": kind, "effect_id": effect_id,
            "resource_id": resource_id, "material_id": created_id, "updated": True}


def remove_text_decoration(root: Path, name: str, track_name: str, segment_index: int,
                           material_id: str) -> Path:
    """Remove a text bubble/effect from one text segment and clean unused material."""
    material_id = material_id.strip()
    if not material_id:
        raise ValueError("material-id cannot be empty")
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track.get("type") not in {"text", "subtitle"}:
            raise ValueError("text decoration requires a text or subtitle track")
        segment = _segment(content, track_name, segment_index)
        refs = segment.get("extra_material_refs", []) or []
        effects = content.setdefault("materials", {}).get("effects", []) or []
        item = next((entry for entry in effects if isinstance(entry, dict) and entry.get("id") == material_id), None)
        if material_id not in refs or not item or item.get("type") not in {"text_shape", "text_effect"}:
            raise ValueError("The selected text segment does not reference this text decoration")
        refs[:] = [ref for ref in refs if ref != material_id]
        used_elsewhere = any(material_id in (other.get("extra_material_refs") or [])
                             for other_track in content.get("tracks", [])
                             for other in other_track.get("segments", []) if other is not segment)
        if not used_elsewhere:
            content["materials"]["effects"] = [entry for entry in effects if entry.get("id") != material_id]

    update_project_json(project, mutate)
    return project


def edit_text_decoration(root: Path, name: str, track_name: str, segment_index: int,
                         material_id: str, *, kind: str | None = None,
                         effect_id: str | None = None, resource_id: str | None = None) -> dict[str, Any]:
    """Change an existing text bubble/effect without disturbing its segment."""
    material_id = material_id.strip()
    if not material_id:
        raise ValueError("material-id cannot be empty")
    if kind is not None and kind not in {"bubble", "effect"}:
        raise ValueError("kind must be bubble or effect")
    if effect_id is None and resource_id is None and kind is None:
        raise ValueError("provide kind, effect-id, or resource-id")
    if effect_id is not None and not effect_id.strip():
        raise ValueError("effect-id cannot be empty")
    if resource_id is not None and not resource_id.strip():
        raise ValueError("resource-id cannot be empty")
    project = _project(root, name)
    changed_id = None

    def mutate(content: dict[str, Any]) -> None:
        nonlocal changed_id
        track = _track(content, track_name)
        if track.get("type") not in {"text", "subtitle"}:
            raise ValueError("text decoration requires a text or subtitle track")
        segment = _segment(content, track_name, segment_index)
        refs = segment.get("extra_material_refs", []) or []
        effects = content.setdefault("materials", {}).setdefault("effects", [])
        original = next((entry for entry in effects if isinstance(entry, dict) and entry.get("id") == material_id), None)
        if material_id not in refs or not original or original.get("type") not in {"text_shape", "text_effect"}:
            raise ValueError("The selected text segment does not reference this text decoration")
        updated = copy.deepcopy(original)
        if effect_id is not None:
            updated["effect_id"] = effect_id.strip()
        if resource_id is not None:
            updated["resource_id"] = resource_id.strip()
        if kind is not None:
            updated["type"] = "text_shape" if kind == "bubble" else "text_effect"
            if kind == "bubble":
                updated["category_id"] = "bubble"
            else:
                updated.pop("category_id", None)
            updated["source_platform"] = 1
        new_effect = str(updated.get("effect_id", ""))
        effect_cache = cache_root() / "effect" / new_effect
        candidates = sorted((item for item in effect_cache.iterdir() if item.is_dir()), key=lambda item: item.name) if effect_cache.is_dir() else []
        if candidates:
            updated["path"] = candidates[-1].as_posix()
        elif effect_id is not None:
            updated.pop("path", None)
        shared = any(material_id in (other.get("extra_material_refs") or [])
                     for other_track in content.get("tracks", [])
                     for other in other_track.get("segments", []) if other is not segment)
        if shared:
            updated["id"] = uuid.uuid4().hex
            refs[:] = [updated["id"] if ref == material_id else ref for ref in refs]
            effects.append(updated)
            changed_id = updated["id"]
        else:
            for index, entry in enumerate(effects):
                if entry.get("id") == material_id:
                    effects[index] = updated
                    break
            changed_id = material_id

    update_project_json(project, mutate)
    return {"draft": str(project), "material_id": changed_id, "updated": True}
