"""Frame extraction helpers for creating editable still-image clips."""

from __future__ import annotations

import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .audio import ffmpeg_executable
from .native_codec import update_project_json
from .speed import source_offset_us
from .timeline import _project, _range, _segment, _track, _recompute_duration


def _extract_frame(source: Path, destination: Path, timestamp_us: int) -> None:
    """Extract a frame, tolerating a timestamp just beyond a short/VFR stream."""
    last_error = ""
    # Jianying material JSON does not always retain source FPS. If its nominal
    # duration rounds past the final packet, walk back in small steps so the
    # reverse clip's first frame remains the last decodable source frame.
    for step in range(31):
        seek_us = max(0, timestamp_us - step * round(1_000_000 / 30))
        command = [ffmpeg_executable(), "-nostdin", "-hide_banner", "-loglevel", "error",
                   "-i", str(source), "-ss", f"{seek_us / 1_000_000:.6f}",
                   "-map", "0:v:0", "-frames:v", "1", "-an", "-c:v", "png", "-y", str(destination)]
        try:
            completed = subprocess.run(command, capture_output=True, timeout=600,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Frame extraction timed out; the draft was not changed") from exc
        if completed.returncode == 0 and destination.is_file():
            return
        last_error = completed.stderr.decode("utf-8", errors="replace")[-2000:].strip()
    raise ValueError(f"Could not extract a video frame at {timestamp_us / 1_000_000:g}s. {last_error}")


def _frame_rate(value: Any) -> float | None:
    """Return a finite frame rate from Jianying's number or ``num/den`` form."""
    if isinstance(value, str) and "/" in value:
        try:
            numerator, denominator = value.split("/", 1)
            value = float(numerator) / float(denominator)
        except (ValueError, ZeroDivisionError):
            return None
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return None
    return rate if math.isfinite(rate) and rate > 0 else None


def _source_frame_period(source: Path, fallback_us: int) -> int:
    """Probe two source PTS values; material JSON often omits the source FPS."""
    command = [ffmpeg_executable(), "-nostdin", "-hide_banner", "-loglevel", "info",
               "-i", str(source), "-map", "0:v:0", "-vf", "showinfo",
               "-frames:v", "2", "-f", "null", "-"]
    try:
        completed = subprocess.run(command, capture_output=True, timeout=600,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return fallback_us
    points = [float(value) for value in re.findall(r"pts_time:([-+]?\d+(?:\.\d+)?)", completed.stderr.decode("utf-8", errors="replace"))]
    if len(points) >= 2 and points[1] > points[0]:
        return max(1, round((points[1] - points[0]) * 1_000_000))
    return fallback_us


def create_freeze_frame(root: Path, name: str, track_name: str, segment_index: int,
                        at: float, duration: float = 1.0,
                        freeze_track: str = "freeze_frame",
                        target_start: float | None = None) -> Path:
    """Extract a source frame and add it as an independent photo segment."""
    for label, value in (("at", at), ("duration", duration)):
        if not math.isfinite(value):
            raise ValueError(f"{label} must be finite")
    if at < 0:
        raise ValueError("at cannot be negative")
    if duration <= 0:
        raise ValueError("duration must be greater than zero")
    if target_start is not None and (not math.isfinite(target_start) or target_start < 0):
        raise ValueError("target-start must be a nonnegative finite number")
    if not freeze_track.strip():
        raise ValueError("freeze track name cannot be empty")
    project = _project(root, name)

    def mutate(content: dict[str, Any]) -> None:
        import pyJianYingDraft as draft
        from pyJianYingDraft.track import Track

        source_track = _track(content, track_name)
        if source_track.get("type") != "video":
            raise ValueError("Freeze frames require a video source track")
        source_segment = _segment(content, track_name, segment_index)
        target = _range(source_segment, "target_timerange")
        if at >= target["duration"] / 1_000_000:
            raise ValueError("at must be inside the selected segment")
        source = _range(source_segment, "source_timerange")
        speed = float(source_segment.get("speed", 1.0))
        if not math.isfinite(speed) or speed <= 0:
            raise ValueError("selected segment has invalid speed")
        refs = source_segment.get("extra_material_refs") or []
        speed_resource = next((item for item in content.get("materials", {}).get("speeds", []) or []
                               if item.get("id") in refs and item.get("curve_speed")), None)
        media = next((item for item in content.get("materials", {}).get("videos", []) or []
                      if item.get("id") == source_segment.get("material_id")), None)
        if not isinstance(media, dict) or media.get("type") != "video":
            raise ValueError("Selected segment must reference a video material")
        media_path = Path(media.get("path") or "")
        if not media_path.is_absolute():
            media_path = project / media_path
        media_path = media_path.resolve()
        if not media_path.is_file():
            raise FileNotFoundError(f"Video media not found: {media_path}")
        if source["start"] < 0 or source["duration"] <= 0 or target["duration"] <= 0:
            raise ValueError("Selected segment has invalid source or target timing")
        if not speed_resource and abs(round(source["duration"] / speed) - target["duration"]) > 1000:
            raise ValueError("Source duration, target duration and speed disagree; inspect the clip first")
        full_duration = int(media.get("duration") or 0)
        if full_duration and source["start"] + source["duration"] > full_duration + 1000:
            raise ValueError("Selected source interval exceeds video duration")
        fps = (_frame_rate(media.get("fps")) or _frame_rate(content.get("fps")) or 30.0)
        frame_period_us = _source_frame_period(media_path, max(1, round(1_000_000 / fps)))
        # Jianying's reverse flag changes playback order; source_timerange still
        # describes the forward interval.  The end boundary is exclusive, so
        # the first reverse frame is one frame before it.
        if speed_resource:
            offset = source_offset_us(speed_resource, source["duration"], target["duration"], round(at * 1_000_000))
            source_time = (source["start"] + source["duration"] - frame_period_us - offset
                           if source_segment.get("reverse") else source["start"] + offset)
            source_time = max(source["start"], min(source["start"] + source["duration"] - 1, source_time))
        elif source_segment.get("reverse"):
            source_time = source["start"] + source["duration"] - frame_period_us - round(at * 1_000_000 * speed)
            source_time = max(source["start"], source_time)
        else:
            source_time = source["start"] + round(at * 1_000_000 * speed)
        full_duration = int(media.get("duration") or 0)
        if full_duration and source_time >= full_duration:
            raise ValueError("Frame time exceeds video duration")
        tracks = content.setdefault("tracks", [])
        matches = [item for item in tracks if item.get("name") == freeze_track]
        if len(matches) > 1:
            raise ValueError(f"Multiple tracks named '{freeze_track}'")
        if matches:
            destination_track = matches[0]
            if destination_track.get("type") != "video":
                raise ValueError("Freeze destination must be a video track")
        else:
            destination_track = Track(draft.TrackType.video, freeze_track, len(tracks), False).export_json()
            destination_track["jianying_tool_track"] = True
            tracks.append(destination_track)
        start_us = target["start"] + round(at * 1_000_000) if target_start is None else round(target_start * 1_000_000)
        duration_us = round(duration * 1_000_000)
        segments = destination_track.setdefault("segments", [])
        for existing in segments:
            interval = _range(existing, "target_timerange")
            if start_us < interval["start"] + interval["duration"] and interval["start"] < start_us + duration_us:
                raise ValueError("Freeze frame overlaps an existing segment on the destination track")
        before = media_path.stat()
        with tempfile.TemporaryDirectory(prefix="jytool-frame-") as staging:
            frame = Path(staging) / "freeze.png"
            _extract_frame(media_path, frame, source_time)
            after = media_path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError("Source media changed while extracting frame")
            material = draft.VideoMaterial(str(frame))
            if material.material_type != "photo":
                raise ValueError("Extracted frame is not a still image")
            material_id = material.material_id
            packaged = project / "media" / "freeze_frames" / material_id / f"freeze_{material_id}.png"
            material.path = str(packaged)
            segment = draft.VideoSegment(material, draft.trange(start_us, duration_us))
            exported = segment.export_json()
            exported["render_index"] = tracks.index(destination_track)
            segments.append(exported)
            segments.sort(key=lambda item: int((item.get("target_timerange") or {}).get("start", 0)))
            materials = content.setdefault("materials", {})
            materials.setdefault("videos", []).append(material.export_json())
            materials.setdefault("speeds", []).append(segment.speed.export_json())
            _recompute_duration(content)
            packaged.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(frame, packaged)

    update_project_json(project, mutate)
    return project
