from __future__ import annotations

import json
import math
import plistlib
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any

from .metadata import write_draft_meta_info
from .native_codec import DraftDecodeError, decode_file, project_content_path, update_project_json
from .paths import install_root
from .timeline import _project, _range, _recompute_duration, _segment, _track


def _replace(value: Any, old: str, new: str) -> Any:
    if isinstance(value, dict):
        return {key: _replace(item, old, new) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace(item, old, new) for item in value]
    return new if value == old else value


def _stamp_macos_platform(content: dict[str, Any]) -> None:
    """Replace pyJianYingDraft's Windows marker on a new macOS draft."""
    if sys.platform != "darwin":
        return
    version = None
    plist = install_root() / "Contents" / "Info.plist"
    try:
        with plist.open("rb") as file_obj:
            value = plistlib.load(file_obj).get("CFBundleShortVersionString")
            version = str(value) if value else None
    except (OSError, plistlib.InvalidFileException):
        pass
    for key in ("platform", "last_modified_platform"):
        marker = content.setdefault(key, {})
        if not isinstance(marker, dict):
            marker = content[key] = {}
        marker.update({"app_id": 3704, "app_source": "lv", "os": "mac"})
        if version:
            marker["app_version"] = version
    # The bundled pyJianYingDraft template targets a newer Windows protocol
    # (110.0.0). Jianying Pro 5.5.0 for macOS writes 103.0.0 and refuses to
    # open the newer marker without prompting for a software upgrade.
    if version == "5.5.0":
        content["new_version"] = "103.0.0"
        content["color_space"] = -1


def _prepare_new_draft_for_platform(content_path: Path) -> None:
    """Write the legacy macOS timeline filename expected by Jianying 5.x."""
    if sys.platform != "darwin":
        return
    (content_path.parent / "draft_info.json").write_bytes(content_path.read_bytes())


def _native_script_edit(project: Path, operation) -> Path:
    """Run pyJianYingDraft against a shadow file, then update the active file."""
    try:
        import pyJianYingDraft as draft
        from pyJianYingDraft.script_file import ScriptFile
    except ModuleNotFoundError as exc:
        raise RuntimeError("pyJianYingDraft is not installed; run: python -m pip install -e .") from exc
    original, _ = decode_file(project_content_path(project))
    shadow = project / f".draft_content.jytool-{uuid.uuid4().hex}.json"
    shadow.write_text(json.dumps(original, ensure_ascii=False, indent=4), encoding="utf-8")
    try:
        script = ScriptFile._load_template(str(shadow))
        operation(script, draft)
        script.save()
        updated = json.loads(shadow.read_text(encoding="utf-8"))
        update_project_json(project, lambda content: (content.clear(), content.update(updated)))
    finally:
        if shadow.exists():
            shadow.unlink()
    return project


def _uses_shadow_script(project: Path, format_name: str) -> bool:
    """Whether pyJianYingDraft must be isolated from the active timeline file."""
    return format_name == "jianying-native" or project_content_path(project).name == "draft_info.json"


def create_video_draft(
    root: Path,
    name: str,
    video: Path,
    *,
    width: int = 1920,
    height: int = 1080,
    duration: float | None = None,
) -> Path:
    """Create a new draft containing one video segment."""
    try:
        import pyJianYingDraft as draft
        from pyJianYingDraft import trange
    except ModuleNotFoundError as exc:
        raise RuntimeError("pyJianYingDraft is not installed; run: python -m pip install -e .") from exc

    video = video.resolve()
    if not video.is_file():
        raise FileNotFoundError(f"Video not found: {video}")
    folder = draft.DraftFolder(str(root.resolve()))
    script = folder.create_draft(name, width, height, allow_replace=False)
    script.append_tracks([draft.TrackSpec(draft.TrackType.video, "main_video")])
    material = draft.VideoMaterial(str(video))
    clip_duration = material.duration if duration is None else int(duration * 1_000_000)
    segment = draft.VideoSegment(material, trange("0s", f"{clip_duration / 1_000_000:g}s"))
    script.add_segment(segment, "main_video")
    script.save()
    draft_path = Path(script.save_path).parent
    packaged_media = draft_path / "media" / video.name
    packaged_media.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(video, packaged_media)
    content_path = draft_path / "draft_content.json"
    content = json.loads(content_path.read_text(encoding="utf-8"))
    _stamp_macos_platform(content)
    content_path.write_text(
        json.dumps(_replace(content, str(video), str(packaged_media)), ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    # Jianying Pro 5.x on macOS loads its timeline from draft_info.json,
    # whereas pyJianYingDraft writes draft_content.json.
    _prepare_new_draft_for_platform(content_path)
    # Upstream leaves every new draft sharing one hardcoded id and an empty
    # name; give it its own identity before Jianying ever indexes it.
    write_draft_meta_info(draft_path, root=root)
    return draft_path


def add_srt_subtitles(root: Path, name: str, srt: Path, *, track_name: str = "subtitle", offset: float = 0) -> Path:
    try:
        import pyJianYingDraft as draft
    except ModuleNotFoundError as exc:
        raise RuntimeError("pyJianYingDraft is not installed; run: python -m pip install -e .") from exc
    if not srt.is_file():
        raise FileNotFoundError(f"SRT file not found: {srt}")
    project = (root / name).resolve()
    try:
        _, format_name = decode_file(project_content_path(project))
    except DraftDecodeError:
        format_name = "json"
    if _uses_shadow_script(project, format_name):
        result = _native_script_edit(
            project,
            lambda script, _draft: script.import_srt(
                str(srt.resolve()), track_name=track_name, time_offset=f"{offset:g}s"
            ),
        )
        _clean_text_speed_refs(project)
        return result
    script = draft.DraftFolder(str(root.resolve())).load_template(name)
    script.import_srt(str(srt.resolve()), track_name=track_name, time_offset=f"{offset:g}s")
    script.save()
    result = Path(script.save_path).parent
    _clean_text_speed_refs(result)
    return result


def _clean_text_speed_refs(project: Path) -> None:
    """Remove stale speed references emitted by old subtitle templates.

    Current Jianying text/subtitle segments do not need a speed material, while
    older pyJianYingDraft templates sometimes leave an id that is not present
    in ``materials.speeds``. Keeping that dangling id makes doctor report a
    false missing-resource warning and can be discarded safely.
    """
    def mutate(content: dict[str, Any]) -> None:
        known = {item.get("id") for pool in (content.get("materials", {}) or {}).values()
                 if isinstance(pool, list) for item in pool if isinstance(item, dict)}
        for track in content.get("tracks", []) or []:
            if track.get("type") not in {"text", "subtitle"}:
                continue
            for segment in track.get("segments", []) or []:
                refs = segment.get("extra_material_refs")
                if isinstance(refs, list):
                    segment["extra_material_refs"] = [ref for ref in refs if ref in known]
    update_project_json(project, mutate)


def replace_video(
    root: Path,
    name: str,
    material_name: str,
    video: Path,
    *,
    material_id: str | None = None,
) -> Path:
    try:
        import pyJianYingDraft as draft
    except ModuleNotFoundError as exc:
        raise RuntimeError("pyJianYingDraft is not installed; run: python -m pip install -e .") from exc
    video = video.resolve()
    if not video.is_file():
        raise FileNotFoundError(f"Video not found: {video}")
    draft_path = (root / name).resolve()
    try:
        _, format_name = decode_file(project_content_path(draft_path))
    except DraftDecodeError:
        format_name = "json"
    if _uses_shadow_script(draft_path, format_name):
        material = draft.VideoMaterial(str(video))
        packaged_media = draft_path / "media" / video.name
        packaged_media.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(video, packaged_media)

        def mutate(content: dict[str, Any]) -> None:
            materials = content.setdefault("materials", {})
            matches = [
                item
                for item in materials.get("videos", [])
                if (item.get("id") == material_id if material_id else item.get("material_name") == material_name)
            ]
            if len(matches) != 1:
                selector = f"id '{material_id}'" if material_id else f"named '{material_name}'"
                available = ", ".join(
                    f"{item.get('material_name', '<unnamed>')}[{item.get('id', '<no-id>')}]"
                    for item in materials.get("videos", [])
                )
                raise ValueError(
                    f"Expected one video material {selector}, found {len(matches)}. Available: {available}"
                )
            old_path = matches[0].get("path")
            matches[0].update({
                "path": str(packaged_media),
                "duration": material.duration,
                "width": material.width,
                "height": material.height,
                "material_type": material.material_type,
            })
            if isinstance(old_path, str):
                replaced = _replace(content, old_path, str(packaged_media))
                content.clear()
                content.update(replaced)

        update_project_json(draft_path, mutate)
        return draft_path
    if material_id:
        raise ValueError("--material-id 仅适用于剪映 11.x 原生草稿；旧版明文草稿请使用 --material")
    script = draft.DraftFolder(str(root.resolve())).load_template(name)
    script.replace_material_by_name(material_name, draft.VideoMaterial(str(video)))
    script.save()
    draft_path = Path(script.save_path).parent
    packaged_media = draft_path / "media" / video.name
    packaged_media.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(video, packaged_media)
    content_path = draft_path / "draft_content.json"
    content = json.loads(content_path.read_text(encoding="utf-8"))
    content_path.write_text(
        json.dumps(_replace(content, str(video), str(packaged_media)), ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return draft_path


def replace_image(
    root: Path,
    name: str,
    material_name: str,
    image: Path,
    *,
    material_id: str | None = None,
) -> Path:
    """Replace a photo material while preserving every segment reference."""
    from PIL import Image

    image = image.resolve()
    if not image.is_file():
        raise FileNotFoundError(f"Image not found: {image}")
    if image.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
        raise ValueError("replace-image requires a still JPG, JPEG, PNG, WEBP, or BMP image")
    with Image.open(image) as opened:
        width, height = opened.size
    project = _project(root, name)
    destination = project / "media" / "images" / "replaced" / (material_id or material_name) / image.name

    def mutate(content: dict[str, Any]) -> None:
        materials = content.setdefault("materials", {})
        matches = [item for item in materials.get("videos", []) or []
                   if isinstance(item, dict) and
                   (item.get("id") == material_id if material_id else
                    (item.get("material_name") == material_name or item.get("name") == material_name)) and
                   (item.get("material_type") == "photo" or item.get("type") == "photo")]
        if len(matches) != 1:
            selector = f"id '{material_id}'" if material_id else f"named '{material_name}'"
            raise ValueError(f"Expected one photo material {selector}, found {len(matches)}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(image, destination)
        old_path = matches[0].get("path")
        matches[0].update(path=str(destination), width=width, height=height,
                          type="photo", material_type="photo")
        if isinstance(old_path, str):
            replaced = _replace(content, old_path, str(destination))
            content.clear()
            content.update(replaced)

    update_project_json(project, mutate)
    return project


def relink_media(root: Path, name: str, material_id: str, media: Path) -> Path:
    """Copy a missing video/audio file into the draft and update its material path."""
    media = media.resolve()
    if not media.is_file():
        raise FileNotFoundError(f"Media not found: {media}")
    material_id = material_id.strip()
    if not material_id:
        raise ValueError("material-id cannot be empty")
    project = _project(root, name)
    destination = project / "media" / "relinked" / material_id / media.name

    def mutate(content: dict[str, Any]) -> None:
        materials = content.setdefault("materials", {})
        found = None
        for pool in ("videos", "audios"):
            for item in materials.get(pool, []) or []:
                if isinstance(item, dict) and str(item.get("id")) == material_id:
                    found = item
                    break
            if found is not None:
                break
        if found is None:
            raise ValueError(f"Video or audio material not found: {material_id}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(media, destination)
        found["path"] = str(destination)

    update_project_json(project, mutate)
    return project


def replace_audio(
    root: Path,
    name: str,
    material_name: str,
    audio: Path,
    *,
    material_id: str | None = None,
) -> Path:
    """Replace an audio material while preserving every segment reference."""
    try:
        import pyJianYingDraft as draft
    except ModuleNotFoundError as exc:
        raise RuntimeError("pyJianYingDraft is not installed; run: python -m pip install -e .") from exc
    audio = audio.resolve()
    if not audio.is_file():
        raise FileNotFoundError(f"Audio not found: {audio}")
    if not material_id and not material_name:
        raise ValueError("material or material-id is required")
    project = _project(root, name)
    material = draft.AudioMaterial(str(audio))
    destination = project / "media" / "replaced-audio" / (material_id or material_name) / audio.name
    old_path: str | None = None
    destination_existed = destination.exists()

    def mutate(content: dict[str, Any]) -> None:
        nonlocal old_path
        materials = content.setdefault("materials", {})
        matches = [item for item in materials.get("audios", []) or []
                   if isinstance(item, dict) and
                   ((item.get("id") == material_id) if material_id else
                    (item.get("name") == material_name or item.get("material_name") == material_name))]
        if len(matches) != 1:
            selector = f"id '{material_id}'" if material_id else f"named '{material_name}'"
            available = ", ".join(
                f"{item.get('name', item.get('material_name', '<unnamed>'))}[{item.get('id', '<no-id>')}]"
                for item in materials.get("audios", []) or [] if isinstance(item, dict)
            )
            raise ValueError(f"Expected one audio material {selector}, found {len(matches)}. Available: {available}")
        selected = matches[0]
        old_path = selected.get("path") if isinstance(selected.get("path"), str) else None
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(audio, destination)
        selected.update({"path": str(destination), "duration": material.duration})
        if old_path:
            replaced = _replace(content, old_path, str(destination))
            content.clear()
            content.update(replaced)

    try:
        update_project_json(project, mutate)
    except Exception:
        if destination.exists() and not destination_existed:
            destination.unlink(missing_ok=True)
        raise
    return project


def append_video(
    root: Path,
    name: str,
    video: Path,
    *,
    track_name: str = "main_video",
    source_start: float = 0,
    source_duration: float | None = None,
    speed: float = 1.0,
    target_start: float | None = None,
) -> Path:
    try:
        import pyJianYingDraft as draft
        from pyJianYingDraft import trange
    except ModuleNotFoundError as exc:
        raise RuntimeError("pyJianYingDraft is not installed; run: python -m pip install -e .") from exc
    video = video.resolve()
    if not video.is_file():
        raise FileNotFoundError(f"Video not found: {video}")
    if speed <= 0:
        raise ValueError("speed must be greater than zero")
    if target_start is not None and (not math.isfinite(target_start) or target_start < 0):
        raise ValueError("target-start must be a nonnegative finite number")
    project = (root / name).resolve()
    try:
        decoded, format_name = decode_file(project_content_path(project))
    except DraftDecodeError:
        decoded = {}
        format_name = "json"
    existing_track = next((track for track in decoded.get("tracks", [])
                           if track.get("name") == track_name), None)
    if existing_track is not None:
        packaged_media = project / "media" / video.name
        packaged_media.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(video, packaged_media)
        # Existing tracks from a template are classified as imported by
        # pyJianYingDraft. Append through the native JSON adapter so the
        # original track can still be reused without rebuilding it.
        def mutate(content: dict[str, Any]) -> None:
            track = _track(content, track_name)
            material = draft.VideoMaterial(str(packaged_media))
            source_duration_us = material.duration if source_duration is None else round(source_duration * 1_000_000)
            source_range = draft.trange(round(source_start * 1_000_000), source_duration_us)
            target_begin = int(content.get("duration", 0)) if target_start is None else round(target_start * 1_000_000)
            target_range = draft.trange(target_begin, round(source_duration_us / speed))
            for existing in track.get("segments", []):
                existing_range = existing.get("target_timerange") or {}
                if target_begin < int(existing_range.get("start", 0)) + int(existing_range.get("duration", 0)) \
                        and int(existing_range.get("start", 0)) < target_range.end:
                    raise ValueError("Video overlaps an existing segment on this track; choose another time or track")
            segment = draft.VideoSegment(material, target_range, source_timerange=source_range, speed=speed)
            track.setdefault("segments", []).append(segment.export_json())
            content.setdefault("materials", {}).setdefault("videos", []).append(material.export_json())
            content.setdefault("materials", {}).setdefault("speeds", []).append(segment.speed.export_json())
            content["duration"] = max(int(content.get("duration", 0)), target_range.end)
        update_project_json(project, mutate)
        return project

    if _uses_shadow_script(project, format_name):
        packaged_media = project / "media" / video.name
        packaged_media.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(video, packaged_media)

        def operation(script, draft):
            if any(track.name == track_name for track in script.list_imported_tracks(draft.TrackType.video)):
                raise ValueError(f"模板轨道 '{track_name}' 不能直接追加片段，请使用新的轨道名")
            if track_name not in script.tracks:
                script.append_track(draft.TrackSpec(draft.TrackType.video, track_name))
            material = draft.VideoMaterial(str(packaged_media))
            source_duration_us = material.duration if source_duration is None else round(source_duration * 1_000_000)
            source_range = draft.trange(round(source_start * 1_000_000), source_duration_us)
            target_begin = script.duration if target_start is None else round(target_start * 1_000_000)
            target_range = draft.trange(target_begin, round(source_duration_us / speed))
            script.add_segment(
                draft.VideoSegment(material, target_range, source_timerange=source_range, speed=speed), track_name
            )

        return _native_script_edit(project, operation)
    script = draft.DraftFolder(str(root.resolve())).load_template(name)
    imported_track = None
    for candidate in script.list_imported_tracks(draft.TrackType.video):
        if candidate.name == track_name:
            imported_track = candidate
            break
    if imported_track is not None:
        raise ValueError(
            f"模板轨道 '{track_name}' 只能替换片段，当前版本不能直接向导入轨道追加片段；请使用新的轨道名"
        )
    if imported_track is None and track_name not in script.tracks:
        script.append_track(draft.TrackSpec(draft.TrackType.video, track_name))
    material = draft.VideoMaterial(str(video))
    source_duration_us = material.duration if source_duration is None else round(source_duration * 1_000_000)
    source_range = trange(round(source_start * 1_000_000), source_duration_us)
    target_begin = script.duration if target_start is None else round(target_start * 1_000_000)
    target_range = trange(target_begin, round(source_duration_us / speed))
    segment = draft.VideoSegment(material, target_range, source_timerange=source_range, speed=speed)
    script.add_segment(segment, track_name)
    script.save()
    draft_path = Path(script.save_path).parent
    packaged_media = draft_path / "media" / video.name
    packaged_media.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(video, packaged_media)
    content_path = project_content_path(draft_path)
    content = json.loads(content_path.read_text(encoding="utf-8"))
    content_path.write_text(
        json.dumps(_replace(content, str(video), str(packaged_media)), ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return draft_path


def append_image(
    root: Path,
    name: str,
    image: Path,
    *,
    track_name: str = "overlay",
    target_start: float | None = None,
    duration: float = 3.0,
) -> Path:
    """Place a still image on a new or existing video track in either draft format."""
    try:
        import pyJianYingDraft as draft
        from pyJianYingDraft.track import Track
    except ModuleNotFoundError as exc:
        raise RuntimeError("pyJianYingDraft is not installed; run: python -m pip install -e .") from exc
    image = image.resolve()
    if not image.is_file():
        raise FileNotFoundError(f"Image not found: {image}")
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be greater than zero")
    if target_start is not None and (not math.isfinite(target_start) or target_start < 0):
        raise ValueError("target-start must be a nonnegative finite number")
    if image.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
        raise ValueError("append-image requires a still JPG, JPEG, PNG, WEBP, or BMP image")
    if not track_name.strip():
        raise ValueError("track name cannot be empty")
    project = _project(root, name)
    duration_us = round(duration * 1_000_000)
    if duration_us < 1:
        raise ValueError("duration must be at least one microsecond")
    material = draft.VideoMaterial(str(image))
    if material.material_type != "photo":
        raise ValueError("append-image accepts still images only; animated media needs a video workflow")
    # Keep same-name imports independent; never overwrite a previously used image.
    packaged_media = project / "media" / "images" / material.material_id / image.name
    material.path = str(packaged_media)

    def mutate(content: dict[str, Any]) -> None:
        from .timeline import _range, _recompute_duration

        tracks = content.setdefault("tracks", [])
        matches = [track for track in tracks if track.get("name") == track_name]
        if len(matches) > 1:
            raise ValueError(f"Multiple tracks named '{track_name}'")
        if matches:
            track = matches[0]
            if track.get("type") != "video":
                raise ValueError("append-image requires a video track")
        else:
            track = Track(draft.TrackType.video, track_name, len(tracks), False).export_json()
            track["jianying_tool_track"] = True
            tracks.append(track)
        start_us = int(content.get("duration", 0)) if target_start is None else round(target_start * 1_000_000)
        segments = track.setdefault("segments", [])
        for existing in segments:
            target = _range(existing, "target_timerange")
            if start_us < target["start"] + target["duration"] and target["start"] < start_us + duration_us:
                raise ValueError("Image overlaps an existing segment on this track; choose another time or track")
        # Keep the standard video-segment volume field; still images simply
        # have no audio stream, so muting this field is unnecessary.
        segment = draft.VideoSegment(material, draft.trange(start_us, duration_us))
        exported = segment.export_json()
        exported["render_index"] = tracks.index(track)
        segments.append(exported)
        segments.sort(key=lambda item: item["target_timerange"].get("start", 0))
        materials = content.setdefault("materials", {})
        materials.setdefault("videos", []).append(material.export_json())
        materials.setdefault("speeds", []).append(segment.speed.export_json())
        _recompute_duration(content)
        packaged_media.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(image, packaged_media)

    update_project_json(project, mutate)
    return project


def append_sticker(
    root: Path,
    name: str,
    resource_id: str,
    *,
    track_name: str = "sticker",
    target_start: float | None = None,
    duration: float = 3.0,
) -> Path:
    """Place a built-in Jianying sticker resource on a sticker track."""
    try:
        import pyJianYingDraft as draft
        from pyJianYingDraft.track import Track
        from pyJianYingDraft.video_segment import StickerSegment
    except ModuleNotFoundError as exc:
        raise RuntimeError("pyJianYingDraft is not installed; run: python -m pip install -e .") from exc
    resource_id = resource_id.strip()
    if not resource_id:
        raise ValueError("sticker resource id cannot be empty")
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be greater than zero")
    if target_start is not None and (not math.isfinite(target_start) or target_start < 0):
        raise ValueError("target-start must be a nonnegative finite number")
    if not track_name.strip():
        raise ValueError("track name cannot be empty")
    project = _project(root, name)
    duration_us = round(duration * 1_000_000)
    if duration_us < 1:
        raise ValueError("duration must be at least one microsecond")

    def mutate(content: dict[str, Any]) -> None:
        tracks = content.setdefault("tracks", [])
        matches = [track for track in tracks if track.get("name") == track_name]
        if len(matches) > 1:
            raise ValueError(f"Multiple tracks named '{track_name}'")
        if matches:
            track = matches[0]
            if track.get("type") != "sticker":
                raise ValueError("append-sticker requires a sticker track")
        else:
            track = Track(draft.TrackType.sticker, track_name, len(tracks), False).export_json()
            track["jianying_tool_track"] = True
            tracks.append(track)
        start_us = int(content.get("duration", 0)) if target_start is None else round(target_start * 1_000_000)
        segments = track.setdefault("segments", [])
        for existing in segments:
            target = _range(existing, "target_timerange")
            if start_us < target["start"] + target["duration"] and target["start"] < start_us + duration_us:
                raise ValueError("Sticker overlaps an existing segment on this track; choose another time or track")
        segment = StickerSegment(resource_id, draft.trange(start_us, duration_us))
        exported = segment.export_json()
        exported["render_index"] = tracks.index(track)
        segments.append(exported)
        segments.sort(key=lambda item: item["target_timerange"].get("start", 0))
        materials = content.setdefault("materials", {})
        materials.setdefault("stickers", []).append(segment.export_material())
        materials.setdefault("speeds", []).append(segment.speed.export_json())
        _recompute_duration(content)

    update_project_json(project, mutate)
    return project


def append_audio(
    root: Path,
    name: str,
    audio: Path,
    *,
    track_name: str = "bgm",
    target_start: float = 0,
    source_start: float = 0,
    source_duration: float | None = None,
    speed: float = 1.0,
    volume: float = 1.0,
    fade_in: float = 0,
    fade_out: float = 0,
    change_pitch: bool = False,
) -> Path:
    """Append to a new or existing audio track using the same adapter in both formats."""
    try:
        import pyJianYingDraft as draft
        from pyJianYingDraft.track import Track
    except ModuleNotFoundError as exc:
        raise RuntimeError("pyJianYingDraft is not installed; run: python -m pip install -e .") from exc
    audio = audio.resolve()
    if not audio.is_file():
        raise FileNotFoundError(f"Audio not found: {audio}")
    for label, value in (("speed", speed), ("volume", volume), ("source-start", source_start),
                         ("target-start", target_start), ("fade-in", fade_in), ("fade-out", fade_out),
                         ("source-duration", source_duration)):
        if value is not None and (not math.isfinite(value) or value < 0):
            raise ValueError(f"{label} must be finite and nonnegative")
    if speed == 0:
        raise ValueError("speed must be greater than zero")
    if not track_name.strip():
        raise ValueError("track name cannot be empty")
    if type(change_pitch) is not bool:
        raise ValueError("change-pitch must be a boolean")
    project = _project(root, name)
    material = draft.AudioMaterial(str(audio))
    source_begin = round(source_start * 1_000_000)
    source_duration_us = material.duration - source_begin if source_duration is None else round(source_duration * 1_000_000)
    target_begin = round(target_start * 1_000_000)
    target_duration = round(source_duration_us / speed)
    if source_begin >= material.duration or source_duration_us < 1 or source_begin + source_duration_us > material.duration:
        raise ValueError("source interval must be positive and within the audio material")
    if target_duration < 1:
        raise ValueError("target duration must be at least one microsecond")
    fade_in_us, fade_out_us = round(fade_in * 1_000_000), round(fade_out * 1_000_000)
    if fade_in_us + fade_out_us > target_duration:
        raise ValueError("audio fades must fit inside the target duration")
    segment = draft.AudioSegment(
        material, draft.trange(target_begin, target_duration),
        source_timerange=draft.trange(source_begin, source_duration_us),
        speed=speed, volume=volume, change_pitch=change_pitch,
    )
    if fade_in_us or fade_out_us:
        segment.add_fade(fade_in_us, fade_out_us)
    packaged_media = project / "media" / "audio" / material.material_id / audio.name
    material.path = str(packaged_media)

    def mutate(content: dict[str, Any]) -> None:
        tracks = content.setdefault("tracks", [])
        matches = [track for track in tracks if track.get("name") == track_name]
        if len(matches) > 1:
            raise ValueError(f"Multiple tracks named '{track_name}'")
        if matches:
            track = matches[0]
            if track.get("type") != "audio":
                raise ValueError("append-audio requires an audio track")
        else:
            track = Track(draft.TrackType.audio, track_name, len(tracks), False).export_json()
            track["jianying_tool_track"] = True
            tracks.append(track)
        segments = track.setdefault("segments", [])
        for existing in segments:
            interval = _range(existing, "target_timerange")
            if target_begin < interval["start"] + interval["duration"] and interval["start"] < target_begin + target_duration:
                raise ValueError("Audio overlaps an existing segment on this track; choose another time or track")
        segments.append(segment.export_json())
        segments.sort(key=lambda item: item["target_timerange"].get("start", 0))
        materials = content.setdefault("materials", {})
        materials.setdefault("audios", []).append(material.export_json())
        materials.setdefault("speeds", []).append(segment.speed.export_json())
        if segment.fade is not None:
            materials.setdefault("audio_fades", []).append(segment.fade.export_json())
        _recompute_duration(content)
        packaged_media.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(audio, packaged_media)

    try:
        update_project_json(project, mutate)
    except Exception:
        from .audio import _remove_unreferenced_audio
        _remove_unreferenced_audio(project, packaged_media)
        raise
    return project


def add_transition(root: Path, name: str, track_name: str, segment_index: int, transition_name: str, duration: float | None = None) -> Path:
    """Add a transition to a video segment in a readable draft."""
    try:
        from pyJianYingDraft import TransitionType
        from pyJianYingDraft.video_segment import Transition
    except ModuleNotFoundError as exc:
        raise RuntimeError("pyJianYingDraft is not installed; run: python -m pip install -e .") from exc
    draft_path = (root / name).resolve()
    content_path = draft_path / "draft_content.json"
    if not content_path.is_file():
        raise FileNotFoundError(f"Readable draft not found: {draft_path}")
    try:
        _, format_name = decode_file(content_path)
    except DraftDecodeError:
        format_name = "json"
    if _uses_shadow_script(draft_path, format_name):
        enum_value = getattr(TransitionType, transition_name, None)
        if enum_value is None:
            raise ValueError(f"Unknown transition '{transition_name}'")
        duration_us = None if duration is None else round(duration * 1_000_000)

        def mutate_native(content: dict[str, Any]) -> None:
            tracks = [track for track in content.get("tracks", []) if track.get("name") == track_name]
            if len(tracks) != 1:
                raise ValueError(f"Expected one track named '{track_name}', found {len(tracks)}")
            track = tracks[0]
            if track.get("type") != "video":
                raise ValueError("Transitions can only be applied to video tracks")
            segments = track.get("segments", [])
            if not 0 <= segment_index < len(segments):
                raise IndexError(f"segment index {segment_index} out of range")
            transition = Transition(enum_value, duration_us)
            segment = segments[segment_index]
            if segment.get("transition") is not None:
                raise ValueError("The selected segment already has a transition")
            segment["transition"] = transition.export_json()
            segment.setdefault("extra_material_refs", []).append(transition.global_id)
            content.setdefault("materials", {}).setdefault("transitions", []).append(transition.export_json())

        update_project_json(draft_path, mutate_native)
        return draft_path
    content = json.loads(content_path.read_text(encoding="utf-8"))
    tracks = [track for track in content.get("tracks", []) if track.get("name") == track_name]
    if len(tracks) != 1:
        raise ValueError(f"Expected one track named '{track_name}', found {len(tracks)}")
    track = tracks[0]
    if track.get("type") != "video":
        raise ValueError("Transitions can only be applied to video tracks")
    segments = track.get("segments", [])
    if not 0 <= segment_index < len(segments):
        raise IndexError(f"segment index {segment_index} out of range")
    enum_value = getattr(TransitionType, transition_name, None)
    if enum_value is None:
        available = ", ".join(item.name for item in TransitionType)
        raise ValueError(f"Unknown transition '{transition_name}'. Available examples: {available[:300]}")
    duration_us = None if duration is None else round(duration * 1_000_000)
    transition = Transition(enum_value, duration_us)
    segment = segments[segment_index]
    if segment.get("transition") is not None:
        raise ValueError("The selected segment already has a transition")
    segment["transition"] = transition.export_json()
    refs = segment.setdefault("extra_material_refs", [])
    refs.append(transition.global_id)
    content.setdefault("materials", {}).setdefault("transitions", []).append(transition.export_json())
    content_path.write_text(json.dumps(content, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return draft_path


def edit_transition(
    root: Path,
    name: str,
    track_name: str,
    segment_index: int,
    *,
    transition_name: str | None = None,
    duration: float | None = None,
) -> Path:
    """Change an existing transition's type and/or duration."""
    if transition_name is None and duration is None:
        raise ValueError("provide transition-name or duration")
    if duration is not None and (not math.isfinite(duration) or duration <= 0):
        raise ValueError("transition duration must be greater than zero")
    from pyJianYingDraft import TransitionType
    from pyJianYingDraft.video_segment import Transition

    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track.get("type") != "video":
            raise ValueError("Transitions can only be applied to video tracks")
        segment = _segment(content, track_name, segment_index)
        old = segment.get("transition")
        if not isinstance(old, dict):
            raise ValueError("The selected segment has no transition")
        selected_name = transition_name or old.get("name")
        enum_value = getattr(TransitionType, selected_name, None)
        if enum_value is None:
            raise ValueError(f"Unknown transition '{selected_name}'")
        duration_us = round(duration * 1_000_000) if duration is not None else old.get("duration")
        if not isinstance(duration_us, int) or duration_us <= 0:
            raise ValueError("existing transition has no valid duration")
        replacement = Transition(enum_value, duration_us).export_json()
        # Keep installation-specific metadata (notably the cached effect path)
        # when the catalogue entry did not change it.
        for key in ("path", "category_id", "category_name"):
            if key in old and key not in replacement:
                replacement[key] = old[key]
        old_id = old.get("id")
        refs = segment.setdefault("extra_material_refs", [])
        refs[:] = [ref for ref in refs if ref != old_id]
        refs.append(replacement["id"])
        segment["transition"] = replacement
        materials = content.setdefault("materials", {})
        transitions = materials.setdefault("transitions", [])
        materials["transitions"] = [item for item in transitions if item.get("id") != old_id]
        materials["transitions"].append(replacement)

    update_project_json(project, mutate)
    return project


def remove_transition(root: Path, name: str, track_name: str, segment_index: int) -> Path:
    """Remove a transition from one video segment and clean its material."""
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track.get("type") != "video":
            raise ValueError("Transitions can only be removed from video tracks")
        segment = _segment(content, track_name, segment_index)
        transition = segment.pop("transition", None)
        transition_ids = {item.get("id") for item in content.get("materials", {}).get("transitions", [])}
        refs = segment.setdefault("extra_material_refs", [])
        removed_ids = set()
        if isinstance(transition, dict) and transition.get("id"):
            removed_ids.add(transition["id"])
        removed_ids.update(ref for ref in refs if ref in transition_ids)
        refs[:] = [ref for ref in refs if ref not in removed_ids]
        if removed_ids:
            materials = content.setdefault("materials", {})
            materials["transitions"] = [item for item in materials.get("transitions", [])
                                          if item.get("id") not in removed_ids]

    update_project_json(project, mutate)
    return project


def clear_track_transitions(root: Path, name: str, track_name: str) -> Path:
    """Remove every transition from one video track and clean its materials."""
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track.get("type") != "video":
            raise ValueError("Transitions can only be removed from video tracks")
        transitions = content.setdefault("materials", {}).get("transitions", [])
        transition_ids = {item.get("id") for item in transitions if item.get("id")}
        removed = set()
        for segment in track.get("segments", []):
            transition = segment.pop("transition", None)
            if isinstance(transition, dict) and transition.get("id"):
                removed.add(transition["id"])
            refs = segment.setdefault("extra_material_refs", [])
            removed.update(ref for ref in refs if ref in transition_ids)
            refs[:] = [ref for ref in refs if ref not in transition_ids]
        if not removed:
            raise ValueError("The selected track has no transitions")
        content["materials"]["transitions"] = [item for item in transitions
                                                 if item.get("id") not in removed]

    update_project_json(project, mutate)
    return project


def add_audio_effect(root: Path, name: str, track_name: str, segment_index: int,
                     effect_name: str, *, category: str = "scene", params: list[float] | None = None) -> Path:
    """Attach a catalogue audio effect to one audio segment."""
    from pyJianYingDraft.metadata import AudioSceneEffectType, ToneEffectType, SpeechToSongType
    classes = {"scene": AudioSceneEffectType, "tone": ToneEffectType, "speech-to-song": SpeechToSongType}
    if category not in classes:
        raise ValueError("audio effect category must be scene, tone, or speech-to-song")
    enum_value = classes[category].from_name(effect_name)
    if params is not None and len(params) > len(enum_value.value.params):
        raise ValueError("too many audio effect parameters")
    for value in params or []:
        if not 0 <= value <= 100:
            raise ValueError("audio effect parameters must be between 0 and 100")
    from pyJianYingDraft.audio_segment import AudioEffect
    from .audio_effects import effect_category
    effect = AudioEffect(enum_value, params).export_json()
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        track = _track(content, track_name)
        if track.get("type") != "audio":
            raise ValueError("audio-effect requires an audio track")
        segment = _segment(content, track_name, segment_index)
        refs = segment.setdefault("extra_material_refs", [])
        pool = content.setdefault("materials", {})
        if pool.get("audio_effects") is None:
            pool["audio_effects"] = []
        materials = pool["audio_effects"]
        if any(item.get("id") in refs and effect_category(item) == effect_category(effect) for item in materials):
            raise ValueError("this audio effect category is already attached")
        materials.append(effect)
        refs.append(effect["id"])

    update_project_json(project, mutate)
    return project
