"""Extract the source audio of a video clip into an editable audio track."""

from __future__ import annotations

import copy
import math
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .native_codec import _project_documents, decode_file, update_project_json
from .timeline import _project, _range, _recompute_duration, _segment, _track
from .speed import validate_curve


def ffmpeg_executable() -> str:
    from imageio_ffmpeg import get_ffmpeg_exe

    return get_ffmpeg_exe()


def _remove_unreferenced_audio(project: Path, packaged: Path) -> None:
    """Clean our unique generated file only if no project document references it."""
    if not packaged.exists():
        return
    try:
        referenced = any(any(item.get("path") == str(packaged)
                             for item in decode_file(doc)[0].get("materials", {}).get("audios", []) or [])
                         for doc in _project_documents(project))
    except Exception:
        return  # A partial multi-document commit may still need this media.
    if not referenced:
        packaged.unlink()


def _extract(source: Path, destination: Path, start: int, duration: int, stream: int, reverse: bool = False) -> None:
    # Output-side seeking decodes through the requested source position. Audio
    # gaps are padded so a late/short audio stream stays aligned with the video.
    audio_filter = "aresample=async=1:first_pts=0,apad"
    if reverse:
        # Reverse only the selected source interval. Jianying's reverse flag
        # applies to the clip's audio as well as its video.
        audio_filter = "aresample=async=1:first_pts=0,areverse,apad"
    command = [ffmpeg_executable(), "-nostdin", "-hide_banner", "-loglevel", "error",
               "-i", str(source), "-map", f"0:a:{stream}", "-vn",
               "-af", audio_filter,
               "-ss", f"{start / 1_000_000:.6f}", "-t", f"{duration / 1_000_000:.6f}",
               "-c:a", "pcm_s16le", "-n", str(destination)]
    try:
        completed = subprocess.run(command, capture_output=True, timeout=600,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Audio extraction timed out; the draft was not changed") from exc
    if completed.returncode:
        message = completed.stderr.decode("utf-8", errors="replace")[-2000:].strip()
        raise ValueError(f"Could not extract audio stream {stream}; check that the video has audio. {message}")


def separate_audio(
    root: Path, name: str, track_name: str, segment_index: int, *,
    audio_track: str = "separated_audio", mute_source: bool = True, stream_index: int = 0,
) -> dict[str, Any]:
    """Extract clip audio, retaining constant speed, volume, pitch mode and fades.

    The generated WAV contains the selected source interval; its source clock
    starts at zero while its target clock matches the original video clip.
    Reverse clips are rendered with a reversed source interval; curve-speed
    clips still need separate time-remapping support.
    """
    import pyJianYingDraft as draft
    from pyJianYingDraft.track import Track

    if not isinstance(audio_track, str) or not audio_track.strip():
        raise ValueError("audio track name cannot be empty")
    if type(stream_index) is not int or stream_index < 0:
        raise ValueError("audio stream index must be a nonnegative integer")
    if type(mute_source) is not bool:
        raise ValueError("mute-source must be a boolean")
    project = _project(root, name)
    packaged = project / "media" / "separated_audio" / f"{uuid.uuid4().hex}.wav"
    result: dict[str, Any] = {}

    def mutate(content: dict[str, Any]) -> None:
        if _track(content, track_name).get("type") != "video":
            raise ValueError("Audio separation requires a video track")
        video = _segment(content, track_name, segment_index)
        materials = content.setdefault("materials", {})
        matches = [item for item in materials.get("videos", []) or []
                   if item.get("id") == video.get("material_id")]
        if len(matches) != 1 or matches[0].get("type") != "video":
            raise ValueError("Selected segment must reference one video material (not a photo)")
        media = matches[0]
        media_path = Path(media.get("path") or "")
        if not media_path.is_absolute():
            media_path = project / media_path
        media_path = media_path.resolve()
        if not media_path.is_file():
            raise FileNotFoundError(f"Video media not found: {media_path}")
        source = _range(video, "source_timerange")
        target = _range(video, "target_timerange")
        speed = float(video.get("speed", 1.0))
        volume = float(video.get("volume", 1.0))
        if source["start"] < 0 or target["start"] < 0:
            raise ValueError("Source and target start must be nonnegative")
        if not math.isfinite(speed) or speed <= 0 or not math.isfinite(volume) or volume < 0:
            raise ValueError("Selected video has invalid speed or volume")
        reversed_clip = bool(video.get("reverse"))
        refs = video.get("extra_material_refs") or []
        speed_resource = next((item for item in materials.get("speeds", []) or []
                               if item.get("id") in refs and item.get("curve_speed")), None)
        if speed_resource:
            validate_curve(speed_resource)
        if not speed_resource and abs(round(source["duration"] / speed) - target["duration"]) > 1000:
            raise ValueError("Source duration, target duration and speed disagree; inspect the clip first")
        full_duration = int(media.get("duration") or 0)
        if full_duration and source["start"] + source["duration"] > full_duration + 1000:
            raise ValueError("Selected source interval exceeds video duration")
        tracks = content.setdefault("tracks", [])
        destinations = [item for item in tracks if item.get("name") == audio_track]
        if len(destinations) > 1:
            raise ValueError(f"Multiple tracks named '{audio_track}'")
        if destinations:
            destination_track = destinations[0]
            if destination_track.get("type") != "audio":
                raise ValueError("Destination must be an audio track")
        else:
            destination_track = Track(draft.TrackType.audio, audio_track, len(tracks), False).export_json()
            destination_track["jianying_tool_track"] = True
            tracks.append(destination_track)
        segments = destination_track.setdefault("segments", [])
        for other in segments:
            interval = _range(other, "target_timerange")
            if target["start"] < interval["start"] + interval["duration"] and interval["start"] < target["start"] + target["duration"]:
                raise ValueError("Extracted audio overlaps an existing segment; choose another audio track")

        before_media = media_path.stat()
        with tempfile.TemporaryDirectory(prefix="jytool-audio-") as staging:
            wav = Path(staging) / "audio.wav"
            _extract(media_path, wav, source["start"], source["duration"], stream_index, reversed_clip)
            after_media = media_path.stat()
            if (before_media.st_size, before_media.st_mtime_ns) != (after_media.st_size, after_media.st_mtime_ns):
                raise ValueError("Source media changed while extracting audio")
            material = draft.AudioMaterial(str(wav), material_name=f"{media_path.stem}_audio.wav")
            if abs(material.duration - source["duration"]) > 1000:
                raise ValueError("Extracted audio duration does not match the selected source interval")
            # Sample rounding may be less than a millisecond. Keep the actual
            # WAV duration and the video's exact timeline boundaries.
            audio = draft.AudioSegment(material, draft.trange(target["start"], target["duration"]),
                                       source_timerange=draft.trange(0, material.duration), speed=speed,
                                       volume=volume, change_pitch=bool(video.get("is_tone_modify", False)))
            exported = audio.export_json()
            exported["target_timerange"] = dict(target)
            exported["common_keyframes"] = []
            if speed_resource:
                # Keep the curve resource on the extracted segment. The WAV is
                # the complete source interval; Jianying performs the same
                # variable remap against its target timerange.
                generated_speed_id = audio.speed.global_id
                exported["extra_material_refs"] = [generated_speed_id if ref == audio.speed.global_id else ref
                                                      for ref in exported.get("extra_material_refs", [])]
            for curve in video.get("common_keyframes") or []:
                if curve.get("property_type") == "KFTypeVolume":
                    cloned = copy.deepcopy(curve)
                    cloned["id"] = uuid.uuid4().hex
                    for point in cloned.get("keyframe_list", []):
                        point["id"] = uuid.uuid4().hex
                    exported["common_keyframes"].append(cloned)
            # Copy the audio-specific resources, so subsequent edits to the
            # independent audio clip cannot change the source video's effects.
            for pool in ("audio_fades", "audio_effects"):
                for resource in list(materials.get(pool) or []):
                    if resource.get("id") in refs:
                        cloned = copy.deepcopy(resource)
                        cloned["id"] = uuid.uuid4().hex
                        materials[pool].append(cloned)
                        exported["extra_material_refs"].append(cloned["id"])
            material.path = str(packaged)
            materials.setdefault("audios", []).append(material.export_json())
            speed_export = audio.speed.export_json()
            if speed_resource:
                speed_export.update({"mode": speed_resource.get("mode", 1),
                                     "curve_speed": copy.deepcopy(speed_resource.get("curve_speed"))})
            materials.setdefault("speeds", []).append(speed_export)
            segments.append(exported)
            segments.sort(key=lambda item: item["target_timerange"].get("start", 0))
            if mute_source:
                video["volume"] = 0.0
                # Volume keyframes override static volume. They moved to the
                # new audio segment; removing them here keeps the video silent.
                video["common_keyframes"] = [curve for curve in video.get("common_keyframes") or []
                                             if curve.get("property_type") != "KFTypeVolume"]
            _recompute_duration(content)
            packaged.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(wav, packaged)
            result.update({"draft": str(project), "audio_track": audio_track,
                           "segment_id": exported["id"], "material_id": material.material_id,
                           "audio_file": str(packaged), "source_muted": mute_source,
                           "target_timerange": dict(target), "speed": speed,
                           "change_pitch": bool(video.get("is_tone_modify", False)),
                           "reverse": reversed_clip, "curve_speed": bool(speed_resource)})

    try:
        update_project_json(project, mutate)
    except Exception:
        # If a multi-document commit partly completed, keep referenced media.
        # Only remove our own unique, unreferenced generated file on failure.
        _remove_unreferenced_audio(project, packaged)
        raise
    return result
