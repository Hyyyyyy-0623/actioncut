"""MCP entrypoint built on the official MCP Python SDK."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, Literal, TypeVar
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO

from mcp.server.mcpserver import MCPServer

from . import __version__
from .edit import (add_audio_effect, add_srt_subtitles, add_transition, append_audio, append_image, append_sticker,
                   append_video, clear_track_transitions, create_video_draft, edit_transition, remove_transition, relink_media,
                   replace_audio, replace_image, replace_video)
from .inspect import (diagnose_draft, inspect_draft,
                       list_draft_resources as inspect_draft_resources,
                       list_drafts, list_text_decorations)
from .bundle import bundle_draft
from .paths import draft_root, install_root
from .project import set_draft_cover
from .timeline import (add_track, delete_segment, delete_track, duplicate_segment, edit_segment,
                       move_segment, move_track, rename_track, set_segment_visibility, set_track_mute, shift_track,
                       split_segment)
from .visual import (add_track_effect, add_track_filter, adjust_segment, attach_effect, attach_mix_mode, crop_segment,
                     clear_keyframes, clear_segment_effects, edit_track_effect, list_resources, remove_effect,
                     set_keyframe, transform_segment)
from .advanced import (add_background, add_chroma, add_mask, attach_animation, attach_text_animation,
                       clear_segment_animations, edit_mask, remove_resource, set_project_settings)
from .text import (append_text_segment as append_text_segment_impl, attach_text_decoration, edit_text_decoration,
                   remove_text_decoration, set_text_segment, style_text_segment)
from .audio_effects import clear_audio_effects, edit_audio_effect, remove_audio_effect
from .audio import separate_audio
from .frames import create_freeze_frame
from .control import export_draft


server = MCPServer(
    "jianying-tool",
    title="Jianying Tool",
    description="Inspect and edit local Jianying Pro drafts.",
    version=__version__,
)

T = TypeVar("T")


def _quiet_call(operation: Callable[[], T]) -> T:
    """Keep library diagnostics off stdout, which is reserved for MCP frames."""
    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        return operation()


def _root(value: str | None) -> Path:
    return Path(value) if value else draft_root()


def _draft(value: str) -> str:
    if not value:
        raise ValueError("draft is required")
    return value


def _path_result(path: Path) -> dict[str, Any]:
    return {"draft": str(path), "updated": True}


@server.tool()
def probe() -> dict[str, Any]:
    """Detect the Jianying installation and local draft root."""
    from .cli import _installed_version

    install = install_root()
    result = {
        "platform": sys.platform,
        "install_root": str(install),
        "installed_version": _installed_version(install),
        "draft_root": str(draft_root()),
        "draft_root_exists": draft_root().is_dir(),
    }
    try:
        from .native_codec import resolve_jianying_version_dir
        result["codec_dir"] = str(resolve_jianying_version_dir())
    except Exception as exc:
        result["codec_dir"] = None
        result["codec_error"] = str(exc)
    return result


@server.tool()
def set_draft_cover_image(draft: str, image: str, root: str | None = None) -> dict[str, Any]:
    """Set the draft card cover image, converting it to Jianying's JPEG cover format."""
    return _quiet_call(lambda: {"cover": str(set_draft_cover(_root(root), _draft(draft), Path(image))),
                                 "draft": draft, "updated": True})


@server.tool()
def list_local_drafts(root: str | None = None) -> list[dict[str, Any]]:
    """List local Jianying drafts."""
    return _quiet_call(lambda: [item.__dict__ for item in list_drafts(_root(root))])


@server.tool()
def inspect_local_draft(draft: str) -> dict[str, Any]:
    """Read tracks, segments, timing, and resources from a draft directory."""
    return _quiet_call(lambda: inspect_draft(Path(_draft(draft))))


@server.tool()
def diagnose_local_draft(draft: str) -> dict[str, Any]:
    """Validate draft references, timing, IDs, and local media without modifying it."""
    return _quiet_call(lambda: diagnose_draft(Path(_draft(draft))))


@server.tool()
def list_draft_resources(draft: str, kind: str | None = None) -> list[dict[str, Any]]:
    """List material IDs, local paths, and sticker resource IDs from a draft."""
    return _quiet_call(lambda: inspect_draft_resources(Path(_draft(draft)), kind))


@server.tool()
def search_local_text_resources(query: str = "", limit: int = 100,
                                root: str | None = None) -> list[dict[str, Any]]:
    """Find downloaded text bubbles/effects used by local drafts."""
    return _quiet_call(lambda: list_text_decorations(_root(root), query, limit))


@server.tool()
def search_resources(kind: str, query: str = "", limit: int = 20, free_only: bool = False) -> dict[str, Any]:
    """Search the bundled Jianying filter, effect, animation, or mask catalog."""
    return _quiet_call(lambda: list_resources(kind, query, limit, free_only))


@server.tool()
def create_track(draft: str, name: str, type: Literal["video", "audio", "text", "sticker", "filter", "effect"], root: str | None = None, index: int | None = None) -> dict[str, Any]:
    """Create a video, audio, text, sticker, filter, or effect track."""
    return _quiet_call(lambda: _path_result(add_track(_root(root), _draft(draft), name, type, index)))


@server.tool()
def append_video_segment(
    draft: str, video: str, track: str = "overlay", root: str | None = None,
    source_start: float = 0, source_duration: float | None = None, speed: float = 1,
    target_start: float | None = None,
) -> dict[str, Any]:
    """Append a video segment to a draft track."""
    return _quiet_call(lambda: _path_result(append_video(_root(root), _draft(draft), Path(video), track_name=track,
                                                         source_start=source_start, source_duration=source_duration,
                                                         speed=speed, target_start=target_start)))


@server.tool()
def add_effect_track_segment(
    draft: str, track: str, name: str, duration: float, kind: Literal["scene", "character"] = "scene",
    start: float = 0, params: list[float] | None = None, root: str | None = None,
) -> dict[str, Any]:
    """Place a scene or character effect on a dedicated effect track."""
    return _quiet_call(lambda: add_track_effect(_root(root), _draft(draft), track, kind, name, start, duration, params=params))


@server.tool()
def append_image_segment(
    draft: str, image: str, track: str = "overlay", root: str | None = None,
    target_start: float | None = None, duration: float = 3.0,
) -> dict[str, Any]:
    """Place a local still image on a video track; timing is measured in seconds."""
    return _quiet_call(lambda: _path_result(append_image(_root(root), _draft(draft), Path(image),
                                                         track_name=track, target_start=target_start, duration=duration)))


@server.tool()
def append_sticker_segment(
    draft: str, resource_id: str, track: str = "sticker", root: str | None = None,
    target_start: float | None = None, duration: float = 3.0,
) -> dict[str, Any]:
    """Place a built-in Jianying sticker resource on a sticker track."""
    return _quiet_call(lambda: _path_result(append_sticker(
        _root(root), _draft(draft), resource_id, track_name=track,
        target_start=target_start, duration=duration)))


@server.tool()
def add_filter_track_segment(
    draft: str, track: str, name: str, duration: float, start: float = 0,
    intensity: float = 100, root: str | None = None,
) -> dict[str, Any]:
    """Place a filter on a dedicated filter track."""
    return _quiet_call(lambda: add_track_filter(_root(root), _draft(draft), track, name, start, duration, intensity=intensity))


@server.tool()
def edit_effect_track_segment(
    draft: str, track: str, segment: int = 0, start: float | None = None,
    duration: float | None = None, intensity: float | None = None,
    params: dict[str, float] | None = None, root: str | None = None,
) -> dict[str, Any]:
    """Edit timing or parameters of a dedicated effect/filter segment."""
    updates = {int(key): value for key, value in (params or {}).items()}
    return _quiet_call(lambda: edit_track_effect(_root(root), _draft(draft), track, segment,
                                                 start=start, duration=duration, intensity=intensity, params=updates))


@server.tool()
def transform_segment_visual(
    draft: str, track: str, segment: int = 0, root: str | None = None,
    x: float | None = None, y: float | None = None, scale: float | None = None,
    rotation: float | None = None, opacity: float | None = None,
) -> dict[str, Any]:
    """Set position, scale, rotation, or opacity for a visual segment."""
    return _quiet_call(lambda: _path_result(transform_segment(_root(root), _draft(draft), track, segment,
                                                              x=x, y=y, scale=scale, rotation=rotation, opacity=opacity)))


@server.tool()
def set_segment_keyframe(
    draft: str, track: str, property: str, segment: int = 0, time: float | None = None,
    value: float | None = None, clear: bool = False, root: str | None = None,
) -> dict[str, Any]:
    """Set or clear a linear visual or audio keyframe."""
    return _quiet_call(lambda: _path_result(set_keyframe(_root(root), _draft(draft), track, segment, property,
                                                         time=time, value=value, clear=clear)))


@server.tool()
def clear_segment_keyframes(draft: str, track: str, segment: int = 0,
                            root: str | None = None) -> dict[str, Any]:
    """Remove every common keyframe series from a timeline segment."""
    return _quiet_call(lambda: _path_result(clear_keyframes(
        _root(root), _draft(draft), track, segment)))


@server.tool()
def clear_segment_visual_effects(draft: str, track: str, segment: int = 0,
                                  root: str | None = None) -> dict[str, Any]:
    """Remove attached filters, video effects, and blend modes from a segment."""
    return _quiet_call(lambda: _path_result(clear_segment_effects(
        _root(root), _draft(draft), track, segment)))


@server.tool()
def adjust_segment_visual(
    draft: str, track: str, segment: int = 0, root: str | None = None,
    brightness: float | None = None, contrast: float | None = None,
    saturation: float | None = None,
) -> dict[str, Any]:
    """Apply fixed brightness, contrast, or saturation to a video segment (-1 to 1)."""
    return _quiet_call(lambda: _path_result(adjust_segment(
        _root(root), _draft(draft), track, segment,
        brightness=brightness, contrast=contrast, saturation=saturation)))


@server.tool()
def import_subtitles(draft: str, srt: str, track: str = "subtitle", offset: float = 0,
                     root: str | None = None) -> dict[str, Any]:
    """Import an SRT subtitle file into a draft."""
    return _quiet_call(lambda: _path_result(add_srt_subtitles(_root(root), _draft(draft), Path(srt),
                                                              track_name=track, offset=offset)))


@server.tool()
def append_text_segment(draft: str, text: str, track: str = "text", root: str | None = None,
                        target_start: float = 0, duration: float = 3,
                        color: str = "#FFFFFF", size: float = 8, opacity: float = 1,
                        bold: bool = False, italic: bool = False,
                        x: float = 0, y: float = 0,
                        align: Literal["left", "center", "right"] = "left",
                        vertical: bool = False, stroke_color: str | None = None,
                        stroke_width: float | None = None, stroke_opacity: float = 1,
                        background_color: str | None = None, background_opacity: float = 1,
                        background_round: float = 0, shadow_color: str | None = None,
                        shadow_opacity: float = 1, shadow_diffuse: float = 15,
                        shadow_distance: float = 5, shadow_angle: float = -45) -> dict[str, Any]:
    """Add a styled text/title segment to a text track."""
    return _quiet_call(lambda: _path_result(append_text_segment_impl(
        _root(root), _draft(draft), text, track_name=track, target_start=target_start,
        duration=duration, color=color, size=size, opacity=opacity,
        bold=bold, italic=italic, x=x, y=y,
        align={"left": 0, "center": 1, "right": 2}[align], vertical=vertical,
        stroke_color=stroke_color, stroke_width=stroke_width, stroke_opacity=stroke_opacity,
        background_color=background_color, background_opacity=background_opacity,
        background_round=background_round, shadow_color=shadow_color,
        shadow_opacity=shadow_opacity, shadow_diffuse=shadow_diffuse,
        shadow_distance=shadow_distance, shadow_angle=shadow_angle)))


@server.tool()
def append_audio_segment(
    draft: str, audio: str, track: str = "bgm", root: str | None = None,
    target_start: float = 0, source_start: float = 0, source_duration: float | None = None,
    speed: float = 1, volume: float = 1, fade_in: float = 0, fade_out: float = 0,
    change_pitch: bool = False,
) -> dict[str, Any]:
    """Append to a new or existing audio track (no overlap), packaging same-name files independently.

    Omitted source_duration uses the remaining audio from source_start.
    change_pitch=True lets pitch follow speed; False preserves pitch.
    """
    return _quiet_call(lambda: _path_result(append_audio(_root(root), _draft(draft), Path(audio), track_name=track,
                                                         target_start=target_start, source_start=source_start,
                                                         source_duration=source_duration, speed=speed,
                                                         volume=volume, fade_in=fade_in, fade_out=fade_out,
                                                         change_pitch=change_pitch)))


@server.tool()
def replace_video_material(draft: str, material: str, video: str, root: str | None = None,
                           material_id: str | None = None) -> dict[str, Any]:
    """Replace a video material while preserving its timeline references."""
    return _quiet_call(lambda: _path_result(replace_video(_root(root), _draft(draft), material, Path(video),
                                                           material_id=material_id)))


@server.tool()
def replace_image_material(draft: str, material: str, image: str, root: str | None = None,
                           material_id: str | None = None) -> dict[str, Any]:
    """Replace a photo material while preserving its timeline references."""
    return _quiet_call(lambda: _path_result(replace_image(
        _root(root), _draft(draft), material, Path(image), material_id=material_id)))


@server.tool()
def replace_audio_material(draft: str, material: str, audio: str, root: str | None = None,
                           material_id: str | None = None) -> dict[str, Any]:
    """Replace a local audio material while preserving its timeline references."""
    return _quiet_call(lambda: _path_result(replace_audio(
        _root(root), _draft(draft), material, Path(audio), material_id=material_id)))


@server.tool()
def create_freeze_frame_segment(draft: str, track: str, at: float, segment: int = 0,
                                duration: float = 1.0, freeze_track: str = "freeze_frame",
                                target_start: float | None = None,
                                root: str | None = None) -> dict[str, Any]:
    """Extract a source video frame as an independent editable photo segment."""
    return _quiet_call(lambda: _path_result(create_freeze_frame(
        _root(root), _draft(draft), track, segment, at, duration, freeze_track, target_start)))


@server.tool()
def export_jianying_draft(draft: str,
                          output_dir: str | None = None,
                          title: str | None = None,
                          output: str | None = None,
                          resolution: str | None = None,
                          format: str | None = None,
                          framerate: str | None = None,
                          close: bool = False,
                          wait: bool = True,
                          timeout: float = 1800) -> dict[str, Any]:
    """Export a named draft through the Windows or macOS Jianying desktop app.

    Drives the app's own export dialog, so the draft is opened first if
    Jianying is sitting on the home page, and the parameters are set on the
    dialog and read back to confirm they took. `title` becomes the filename;
    `output_dir` is where it lands; `resolution`, `format` and `framerate` pick
    from what the dialog offers (480P..原始, MOV/MP4/MXF, 24..120).

    Anything left unset is left alone, so the dialog keeps whatever it had.
    Asking for a draft that is not the one open fails rather than exporting the
    wrong one. `close` dismisses the success dialog afterwards and never
    touches 发布, which would publish the video.

    Windows uses verified screenshot templates. macOS uses the native
    Accessibility tree and requires Accessibility permission for the process
    running this MCP server.
    """
    directory = Path(output_dir) if output_dir else Path(output) if output else None
    return _quiet_call(lambda: export_draft(
        _draft(draft),
        output_dir=directory,
        title=title,
        resolution=resolution,
        format=format,
        framerate=framerate,
        close=close,
        wait=wait,
        timeout=timeout))


@server.tool()
def separate_video_audio(draft: str, track: str, segment: int = 0,
                         audio_track: str = "separated_audio", mute_source: bool = True,
                         stream_index: int = 0, root: str | None = None) -> dict[str, Any]:
    """Extract a video's source audio to a WAV and aligned audio track, muting the video by default.

    Copies constant speed, pitch mode, volume keyframes, fades and audio effects.
    Reverse clips have their selected audio interval reversed. Curve-speed clips
    are currently unsupported. Other enhancement
    processing such as noise reduction and vocal separation is not rendered.
    """
    return _quiet_call(lambda: separate_audio(_root(root), _draft(draft), track, segment,
                                              audio_track=audio_track, mute_source=mute_source,
                                              stream_index=stream_index))


@server.tool()
def relink_media_material(draft: str, material_id: str, media: str,
                          root: str | None = None) -> dict[str, Any]:
    """Copy a replacement video/audio file into the draft and update its path."""
    return _quiet_call(lambda: _path_result(relink_media(_root(root), _draft(draft), material_id, Path(media))))


@server.tool()
def add_audio_track_effect(draft: str, track: str, name: str, category: str = "scene",
                           segment: int = 0, params: list[float] | None = None,
                           root: str | None = None) -> dict[str, Any]:
    """Attach a catalogue audio effect to an audio segment."""
    return _quiet_call(lambda: _path_result(add_audio_effect(_root(root), _draft(draft), track, segment, name,
                                                              category=category, params=params)))


@server.tool()
def edit_audio_track_effect(draft: str, track: str, material_id: str,
                            parameters: dict[str, float], segment: int = 0,
                            root: str | None = None) -> dict[str, Any]:
    """Adjust audio effect parameters using 0-100 percentages."""
    updates = {int(key): value for key, value in parameters.items()}
    return _quiet_call(lambda: edit_audio_effect(_root(root), _draft(draft), track, segment, material_id,
                                                 parameters=updates))


@server.tool()
def remove_audio_track_effect(draft: str, track: str, material_id: str,
                              segment: int = 0, root: str | None = None) -> dict[str, Any]:
    """Remove an audio effect from an audio segment."""
    return _quiet_call(lambda: remove_audio_effect(_root(root), _draft(draft), track, segment, material_id))


@server.tool()
def clear_audio_segment_effects(draft: str, track: str, segment: int = 0,
                                root: str | None = None) -> dict[str, Any]:
    """Remove all audio effects attached to an audio segment."""
    return _quiet_call(lambda: _path_result(clear_audio_effects(
        _root(root), _draft(draft), track, segment)))


@server.tool()
def add_video_transition(draft: str, track: str, name: str, segment: int = 0,
                         duration: float | None = None, root: str | None = None) -> dict[str, Any]:
    """Add a transition to a video segment."""
    return _quiet_call(lambda: _path_result(add_transition(_root(root), _draft(draft), track, segment, name, duration)))


@server.tool()
def edit_video_transition(draft: str, track: str, segment: int = 0,
                          name: str | None = None, duration: float | None = None,
                          root: str | None = None) -> dict[str, Any]:
    """Change an existing transition's type and/or duration."""
    return _quiet_call(lambda: _path_result(edit_transition(
        _root(root), _draft(draft), track, segment,
        transition_name=name, duration=duration)))


@server.tool()
def remove_video_transition(draft: str, track: str, segment: int = 0,
                            root: str | None = None) -> dict[str, Any]:
    """Remove a transition from a video segment and clean its unused material."""
    return _quiet_call(lambda: _path_result(remove_transition(
        _root(root), _draft(draft), track, segment)))


@server.tool()
def clear_video_track_transitions(draft: str, track: str,
                                  root: str | None = None) -> dict[str, Any]:
    """Remove every transition from a video track."""
    return _quiet_call(lambda: _path_result(clear_track_transitions(
        _root(root), _draft(draft), track)))


@server.tool()
def clear_timeline_segment_animations(draft: str, track: str, segment: int = 0,
                                      root: str | None = None) -> dict[str, Any]:
    """Remove every animation attached to a timeline segment."""
    return _quiet_call(lambda: _path_result(clear_segment_animations(
        _root(root), _draft(draft), track, segment)))


@server.tool()
def edit_timeline_segment(
    draft: str, track: str, segment: int = 0, root: str | None = None,
    source_start: float | None = None, source_duration: float | None = None,
    target_start: float | None = None, speed: float | None = None,
    volume: float | None = None, mute: bool | None = None, fade_in: float | None = None,
    fade_out: float | None = None, reverse: bool | None = None,
    change_pitch: bool | None = None,
) -> dict[str, Any]:
    """Edit timing, speed, volume, mute, reverse or fades. mute=False restores a muted segment's previous volume; change_pitch=True follows speed, False preserves pitch."""
    return _quiet_call(lambda: _path_result(edit_segment(_root(root), _draft(draft), track, segment,
                                                         source_start=source_start, source_duration=source_duration,
                                                         target_start=target_start, speed=speed, volume=volume,
                                                         mute=mute, fade_in=fade_in, fade_out=fade_out,
                                                         reverse=reverse, change_pitch=change_pitch)))


@server.tool()
def split_timeline_segment(draft: str, track: str, at: float, segment: int = 0,
                           root: str | None = None) -> dict[str, Any]:
    """Split a video, audio, text, or subtitle segment at a local time."""
    return _quiet_call(lambda: _path_result(split_segment(_root(root), _draft(draft), track, segment, at)))


@server.tool()
def duplicate_timeline_segment(draft: str, track: str, segment: int = 0,
                               target_start: float | None = None, root: str | None = None) -> dict[str, Any]:
    """Duplicate a timeline segment."""
    return _quiet_call(lambda: _path_result(duplicate_segment(_root(root), _draft(draft), track, segment, target_start)))


@server.tool()
def remove_timeline_segment(draft: str, track: str, segment: int = 0,
                           root: str | None = None) -> dict[str, Any]:
    """Delete one timeline segment and clean owned resources."""
    return _quiet_call(lambda: _path_result(delete_segment(_root(root), _draft(draft), track, segment)))


@server.tool()
def remove_timeline_track(draft: str, track: str, root: str | None = None) -> dict[str, Any]:
    """Delete an entire timeline track."""
    return _quiet_call(lambda: _path_result(delete_track(_root(root), _draft(draft), track)))


@server.tool()
def move_timeline_track(draft: str, track: str, index: int, root: str | None = None) -> dict[str, Any]:
    """Move a timeline track to an absolute layer index."""
    return _quiet_call(lambda: _path_result(move_track(_root(root), _draft(draft), track, index)))


@server.tool()
def rename_timeline_track(draft: str, track: str, name: str, root: str | None = None) -> dict[str, Any]:
    """Rename a timeline track while preserving all segments and resources."""
    return _quiet_call(lambda: _path_result(rename_track(_root(root), _draft(draft), track, name)))


@server.tool()
def shift_timeline_track(draft: str, track: str, delta: float, root: str | None = None) -> dict[str, Any]:
    """Shift every segment on a track by signed seconds."""
    return _quiet_call(lambda: _path_result(shift_track(_root(root), _draft(draft), track, delta)))


@server.tool()
def set_timeline_track_mute(draft: str, track: str, muted: bool = True,
                            root: str | None = None) -> dict[str, Any]:
    """Mute or unmute an entire audio/video track."""
    return _quiet_call(lambda: _path_result(set_track_mute(_root(root), _draft(draft), track, muted)))


@server.tool()
def set_timeline_segment_visibility(draft: str, track: str, visible: bool = True,
                                    segment: int = 0, root: str | None = None) -> dict[str, Any]:
    """Show or hide one timeline segment without removing its media."""
    return _quiet_call(lambda: _path_result(set_segment_visibility(
        _root(root), _draft(draft), track, segment, visible)))


@server.tool()
def move_timeline_segment(draft: str, from_track: str, to_track: str, segment: int = 0,
                          target_start: float | None = None, root: str | None = None) -> dict[str, Any]:
    """Move one segment between compatible tracks and optionally change its start time."""
    return _quiet_call(lambda: _path_result(move_segment(
        _root(root), _draft(draft), from_track, to_track, segment, target_start)))


@server.tool()
def crop_video_segment(draft: str, track: str, segment: int = 0, root: str | None = None,
                       left: float | None = None, top: float | None = None,
                       right: float | None = None, bottom: float | None = None) -> dict[str, Any]:
    """Crop a video using normalized top-left coordinates."""
    return _quiet_call(lambda: _path_result(crop_segment(_root(root), _draft(draft), track, segment,
                                                         left=left, top=top, right=right, bottom=bottom)))


@server.tool()
def attach_video_effect(draft: str, track: str, name: str, kind: Literal["scene", "character", "filter"] = "scene",
                        segment: int = 0, params: list[float] | None = None,
                        root: str | None = None) -> dict[str, Any]:
    """Attach a catalogue filter or video effect to a video segment."""
    catalog_kind = "video-effect" if kind == "scene" else "face-effect" if kind == "character" else "filter"
    return _quiet_call(lambda: attach_effect(_root(root), _draft(draft), track, segment, catalog_kind, name,
                                              params=params))


@server.tool()
def remove_video_effect(draft: str, track: str, material_id: str, segment: int = 0,
                        root: str | None = None) -> dict[str, Any]:
    """Unlink a filter/video effect or remove a dedicated effect-track segment."""
    return _quiet_call(lambda: _path_result(remove_effect(_root(root), _draft(draft), track, segment, material_id)))


@server.tool()
def set_video_mix_mode(draft: str, track: str, name: str, segment: int = 0,
                       root: str | None = None) -> dict[str, Any]:
    """Set a video segment's blend mode."""
    return _quiet_call(lambda: attach_mix_mode(_root(root), _draft(draft), track, segment, name))


@server.tool()
def add_segment_animation(draft: str, track: str, name: str, kind: str = "in", segment: int = 0,
                          duration: float | None = None, root: str | None = None) -> dict[str, Any]:
    """Add an intro, outro, or group animation to a video segment."""
    return _quiet_call(lambda: attach_animation(_root(root), _draft(draft), track, segment, kind, name, duration))


@server.tool()
def add_text_segment_animation(draft: str, track: str, name: str, kind: str = "in", segment: int = 0,
                               duration: float | None = None, root: str | None = None) -> dict[str, Any]:
    """Add an intro, outro, or loop animation to a text segment."""
    return _quiet_call(lambda: attach_text_animation(_root(root), _draft(draft), track, segment, kind, name, duration))


@server.tool()
def add_video_mask(draft: str, track: str, name: str, segment: int = 0, root: str | None = None,
                   center_x: float = 0, center_y: float = 0, size: float = 0.5,
                   rotation: float = 0, feather: float = 0, invert: bool = False,
                   rect_width: float | None = None, round_corner: float | None = None,
                   expansion: float = 0) -> dict[str, Any]:
    """Add a mask to a video segment."""
    return _quiet_call(lambda: add_mask(_root(root), _draft(draft), track, segment, name,
                                        center_x=center_x, center_y=center_y, size=size,
                                        rotation=rotation, feather=feather, invert=invert,
                                        rect_width=rect_width, round_corner=round_corner,
                                        expansion=expansion))


@server.tool()
def edit_video_mask(draft: str, track: str, segment: int = 0, root: str | None = None,
                    center_x: float | None = None, center_y: float | None = None,
                    size: float | None = None, rotation: float | None = None,
                    feather: float | None = None, invert: bool | None = None,
                    rect_width: float | None = None,
                    round_corner: float | None = None,
                    expansion: float | None = None) -> dict[str, Any]:
    """Edit an existing mask; unsupported controls in compact Jianying 11.x masks fail clearly."""
    return _quiet_call(lambda: edit_mask(
        _root(root), _draft(draft), track, segment,
        center_x=center_x, center_y=center_y, size=size, rotation=rotation,
        feather=feather, invert=invert, rect_width=rect_width,
        round_corner=round_corner, expansion=expansion))


@server.tool()
def add_video_chroma(draft: str, track: str, color: str, segment: int = 0, root: str | None = None,
                     intensity: float = 20, shadow: float = 0, edge_smooth: float = 0,
                     spill: float = 0) -> dict[str, Any]:
    """Add a chroma key to a video segment."""
    return _quiet_call(lambda: add_chroma(_root(root), _draft(draft), track, segment, color,
                                           intensity=intensity, shadow=shadow,
                                           edge_smooth=edge_smooth, spill=spill))


@server.tool()
def add_video_background(draft: str, track: str, type: Literal["blur", "color"], segment: int = 0,
                         root: str | None = None, blur: float = 0.0625,
                         color: str = "#00000000") -> dict[str, Any]:
    """Add a blur or color canvas background to a video segment."""
    return _quiet_call(lambda: add_background(_root(root), _draft(draft), track, segment, type,
                                              blur=blur, color=color))


@server.tool()
def remove_segment_resource(draft: str, track: str, material_id: str, segment: int = 0,
                            root: str | None = None) -> dict[str, Any]:
    """Remove an animation, mask, chroma, or background resource."""
    return _quiet_call(lambda: _path_result(remove_resource(_root(root), _draft(draft), track, segment, material_id)))


@server.tool()
def replace_segment_text(draft: str, track: str, text: str, segment: int = 0,
                         root: str | None = None) -> dict[str, Any]:
    """Replace subtitle/title text while preserving visual styling."""
    return _quiet_call(lambda: _path_result(set_text_segment(_root(root), _draft(draft), track, segment, text)))


@server.tool()
def add_text_decoration(draft: str, track: str, kind: Literal["bubble", "effect"],
                        effect_id: str, segment: int = 0, resource_id: str | None = None,
                        root: str | None = None) -> dict[str, Any]:
    """Attach a Jianying text bubble or text effect to a subtitle/title segment."""
    return _quiet_call(lambda: attach_text_decoration(
        _root(root), _draft(draft), track, segment, kind, effect_id, resource_id))


@server.tool()
def remove_text_decoration_resource(draft: str, track: str, material_id: str,
                                    segment: int = 0, root: str | None = None) -> dict[str, Any]:
    """Remove a text bubble/effect and clean its unused material resource."""
    return _quiet_call(lambda: _path_result(remove_text_decoration(
        _root(root), _draft(draft), track, segment, material_id)))


@server.tool()
def edit_text_decoration_resource(draft: str, track: str, material_id: str,
                                  segment: int = 0, kind: Literal["bubble", "effect"] | None = None,
                                  effect_id: str | None = None, resource_id: str | None = None,
                                  root: str | None = None) -> dict[str, Any]:
    """Change an existing text bubble/effect while preserving the segment."""
    return _quiet_call(lambda: edit_text_decoration(
        _root(root), _draft(draft), track, segment, material_id,
        kind=kind, effect_id=effect_id, resource_id=resource_id))


@server.tool()
def style_text_segment_visual(
    draft: str, track: str, segment: int = 0, root: str | None = None,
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
) -> dict[str, Any]:
    """Edit text color, typography, placement, stroke, background, and shadow."""
    return _quiet_call(lambda: _path_result(style_text_segment(
        _root(root), _draft(draft), track, segment, color=color, size=size, opacity=opacity,
        bold=bold, italic=italic, underline=underline, x=x, y=y,
        stroke_color=stroke_color, stroke_width=stroke_width, stroke_opacity=stroke_opacity,
        no_stroke=no_stroke, background_color=background_color,
        background_opacity=background_opacity, background_round=background_round,
        background_height=background_height, background_width=background_width,
        background_x=background_x, background_y=background_y, no_background=no_background,
        shadow_color=shadow_color, shadow_opacity=shadow_opacity, shadow_diffuse=shadow_diffuse,
        shadow_distance=shadow_distance, shadow_angle=shadow_angle, no_shadow=no_shadow)))


@server.tool()
def bundle_local_draft(source: str, target: str) -> dict[str, Any]:
    """Copy a draft and package its referenced local media."""
    return _quiet_call(lambda: bundle_draft(Path(source), Path(target)))


@server.tool()
def create_video_project(name: str, video: str, root: str | None = None,
                         width: int = 1920, height: int = 1080,
                         duration: float | None = None) -> dict[str, Any]:
    """Create a new draft containing one video segment."""
    return _quiet_call(lambda: _path_result(create_video_draft(
        _root(root), name, Path(video), width=width, height=height, duration=duration)))


@server.tool()
def update_project_settings(
    draft: str, root: str | None = None, width: int | None = None,
    height: int | None = None, ratio: str | None = None, fps: float | None = None,
) -> dict[str, Any]:
    """Change canvas dimensions, aspect ratio, or frame rate of a draft."""
    return _quiet_call(lambda: set_project_settings(
        _root(root), _draft(draft), width=width, height=height, ratio=ratio, fps=fps))


@server.tool()
def synthesize_voiceover(
    draft: str, script: str, root: str | None = None, track: str = "bgm",
    engine: str = "auto", voice: str = "en-US-GuyNeural", rate: str = "+0%",
    pitch: str = "+0Hz", piper_model: str = "en_US-libritts_r-medium",
    piper_speaker: int = 0, volume: float = 1.0, fade_in: float = 0.0,
    fade_out: float = 0.0, gap: float = 0.35, subtitles: bool = False,
    subtitle_track: str = "subtitle",
) -> dict[str, Any]:
    """Synthesise a narration script into a voiceover track.

    The script is one cue per line; an optional MM:SS.s prefix pins a cue's
    start time and untimed cues are laid out in order. engine=auto tries the
    Microsoft Edge voices and falls back to the offline Piper model for the
    whole run, so a network or rate-limit failure cannot half-narrate a draft.
    Set subtitles=True to also import the narration as a subtitle track.
    """
    from .tts import add_voiceover

    return _quiet_call(lambda: add_voiceover(
        _root(root), _draft(draft), Path(script), track=track, engine=engine,
        voice=voice, rate=rate, pitch=pitch, model=piper_model, speaker=piper_speaker,
        volume=volume, fade_in=fade_in, fade_out=fade_out, gap=gap,
        subtitles=subtitles, subtitle_track=subtitle_track))


@server.tool()
def transcribe_media(
    media: str, draft: str | None = None, root: str | None = None,
    track: str = "subtitle", out: str | None = None, model: str = "small",
    language: str | None = None, offset: float = 0.0, vad: bool = True,
) -> dict[str, Any]:
    """Offline speech-to-text; optionally imports the result into a draft.

    Runs locally with faster-whisper, so it needs no network. Pass draft= to
    place the transcript on a subtitle track, out= to keep the SRT file, or
    neither to get the SRT text back. Turn vad off for quiet on-set audio,
    where the voice-activity filter can drop short lines.
    """
    import tempfile

    from .asr import to_srt, transcribe

    def run() -> dict[str, Any]:
        utterances, detected = transcribe(Path(media), model=model,
                                          language=language, vad=vad)
        text = to_srt(utterances, offset=offset)
        written: Path | None = Path(out) if out else None
        if written is not None:
            written.write_text(text, encoding="utf-8")
        if draft:
            if written is None:
                written = Path(tempfile.mkdtemp(prefix="jianying-asr-")) / f"{Path(media).stem}.srt"
                written.write_text(text, encoding="utf-8")
            add_srt_subtitles(_root(root), _draft(draft), written, track_name=track)
        return {"media": str(media), "language": detected,
                "utterances": len(utterances), "srt": str(written) if written else None,
                "draft": draft, "text": None if written else text}

    return _quiet_call(run)


def main() -> int:
    server.run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
