from __future__ import annotations

import math
import shutil
import uuid
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .scan import load_index, probe_video
from .util import ActionCutError, find_ffmpeg, now_iso, read_json, run_process, write_json


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = []
    if bold:
        candidates += [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\segoeuib.ttf"]
    candidates += [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _audio_db_curve(path: Path, window: float) -> tuple[list[float], float]:
    sr = 8000
    command = [
        find_ffmpeg(),
        "-v",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sr),
        "-f",
        "s16le",
        "-",
    ]
    completed = run_process(command)
    raw = completed.stdout
    if not raw:
        return [], -120.0
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    win = max(1, int(round(sr * window)))
    usable = (len(samples) // win) * win
    if usable == 0:
        return [], -120.0
    frames = samples[:usable].reshape(-1, win)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    db = 20.0 * np.log10(np.maximum(rms, 1e-6))
    return [round(float(max(-120.0, v)), 2) for v in db], float(np.mean(db))


def _motion_curves(path: Path, fps: float) -> tuple[list[float], list[float], list[float]]:
    width, height = 160, 90
    command = [
        find_ffmpeg(),
        "-v",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-an",
        "-vf",
        f"fps={fps},scale={width}:{height}:flags=area,format=gray",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "-",
    ]
    completed = run_process(command)
    raw = completed.stdout
    frame_bytes = width * height
    count = len(raw) // frame_bytes
    if count == 0:
        return [], [], []
    frames = np.frombuffer(raw[: count * frame_bytes], dtype=np.uint8).reshape(count, height, width).astype(np.int16)
    diff = np.zeros(count, dtype=np.float32)
    if count > 1:
        diff[1:] = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2), dtype=np.float32) / 255.0
    brightness = frames.mean(axis=(1, 2), dtype=np.float32) / 255.0
    return [round(float(x), 5) for x in diff], [round(float(x), 4) for x in brightness], [i / fps for i in range(count)]


def _make_contact_sheets(
    path: Path,
    out_dir: Path,
    temp_dir: Path,
    *,
    video_id: str,
    filename: str,
    duration: float,
    sample_fps: float,
    cols: int,
    rows: int,
    thumb_width: int,
    start_offset: float = 0.0,
    clip_start: float | None = None,
    clip_duration: float | None = None,
) -> list[dict[str, Any]]:
    if temp_dir.exists():
        shutil.rmtree(temp_dir)
    frames_dir = temp_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    try:
        command: list[str | Path] = [
            find_ffmpeg(),
            "-v",
            "error",
            "-nostdin",
            "-y",
        ]
        if clip_start is not None and clip_duration is not None:
            command += ["-ss", f"{clip_start:.6f}", "-t", f"{clip_duration:.6f}"]
        command += [
                "-i",
                str(path),
                "-an",
                "-vf",
                f"fps={sample_fps},scale={thumb_width}:-2:flags=lanczos",
                "-q:v",
                "3",
                str(frames_dir / "frame_%05d.jpg"),
        ]
        run_process(command)
        frame_paths = sorted(frames_dir.glob("frame_*.jpg"))
        if not frame_paths:
            return []
        probe = Image.open(frame_paths[0])
        thumb_height = probe.height
        probe.close()
        per_sheet = cols * rows
        gap = 12
        header_height = 64
        label_height = 36
        sheet_width = gap + cols * (thumb_width + gap)
        sheet_height = header_height + rows * (thumb_height + label_height + gap) + gap
        out_dir.mkdir(parents=True, exist_ok=True)
        sheets: list[dict[str, Any]] = []
        title_font = _font(24, True)
        meta_font = _font(16)
        label_font = _font(17, True)
        for sheet_index, offset in enumerate(range(0, len(frame_paths), per_sheet), start=1):
            subset = frame_paths[offset : offset + per_sheet]
            image = Image.new("RGB", (sheet_width, sheet_height), "#0b1020")
            draw = ImageDraw.Draw(image)
            draw.rectangle((0, 0, sheet_width, 5), fill="#22d3ee")
            draw.text((gap + 4, 14), f"{video_id}  /  {filename}", font=title_font, fill="#f8fafc")
            first_t = start_offset + offset / sample_fps
            last_t = start_offset + (offset + len(subset) - 1) / sample_fps
            info = f"镜头采帧 {sample_fps:g} fps   ·   {first_t:05.1f}–{last_t:05.1f}s   ·   {sheet_index}/{(len(frame_paths) + per_sheet - 1) // per_sheet}"
            bbox = draw.textbbox((0, 0), info, font=meta_font)
            draw.text((sheet_width - gap - 4 - (bbox[2] - bbox[0]), 24), info, font=meta_font, fill="#94a3b8")
            sheet_first = None
            sheet_last = None
            for slot, frame_path in enumerate(subset):
                row, col = divmod(slot, cols)
                x = gap + col * (thumb_width + gap)
                y = header_height + row * (thumb_height + label_height + gap)
                with Image.open(frame_path) as thumb:
                    image.paste(thumb.convert("RGB"), (x, y))
                t = start_offset + (offset + slot) / sample_fps
                sheet_first = t if sheet_first is None else sheet_first
                sheet_last = t
                draw.rectangle((x, y + thumb_height, x + thumb_width, y + thumb_height + label_height), fill="#111827")
                draw.rounded_rectangle((x + 8, y + thumb_height + 5, x + 82, y + thumb_height + label_height - 5), radius=6, fill="#0e7490")
                draw.text((x + 16, y + thumb_height + 7), f"{t:07.2f}s", font=label_font, fill="#ecfeff")
                draw.text((x + 94, y + thumb_height + 8), f"frame #{offset + slot + 1:03d}", font=meta_font, fill="#94a3b8")
            name = f"sheet_{sheet_index:02d}.jpg"
            image.save(out_dir / name, format="JPEG", quality=90, optimize=True)
            sheets.append(
                {
                    "file": name,
                    "start": round(sheet_first or 0.0, 3),
                    "end": round(sheet_last or 0.0, 3),
                    "frames": len(subset),
                }
            )
        return sheets
    finally:
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)


def analyze_video(
    project_dir: Path,
    video: dict[str, Any],
    *,
    sample_fps: float = 1.0,
    motion_fps: float = 4.0,
    window_seconds: float = 0.5,
    silence_db: float = -45.0,
    cols: int = 4,
    rows: int = 3,
    thumb_width: int = 480,
) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    path = Path(video["path"])
    if not path.is_file():
        raise ActionCutError(f"视频文件已不存在：{path}")
    if sample_fps <= 0 or motion_fps <= 0 or window_seconds <= 0:
        raise ActionCutError("采样帧率与时间窗必须大于 0")
    out_dir = project_dir / "analysis" / video["video_id"]
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale_sheet in out_dir.glob("sheet_*.jpg"):
        stale_sheet.unlink()
    duration = float(video["duration"])

    motion, brightness, motion_times = _motion_curves(path, motion_fps)
    audio_db: list[float] = []
    mean_db = -120.0
    has_audio = bool(video.get("has_audio"))
    if has_audio:
        audio_db, mean_db = _audio_db_curve(path, window_seconds)

    # A scene-change heuristic on the tiny motion curve.  This is deliberately
    # called a *candidate*: the visual review pass makes the final judgement.
    cut_candidates: list[float] = []
    if len(motion) > 2:
        arr = np.asarray(motion, dtype=np.float32)
        median = float(np.median(arr))
        mad = float(np.median(np.abs(arr - median)))
        threshold = max(0.11, median + 8.0 * mad)
        for i in range(1, len(arr) - 1):
            if arr[i] >= threshold and arr[i] >= arr[i - 1] and arr[i] >= arr[i + 1]:
                if not cut_candidates or motion_times[i] - cut_candidates[-1] > 0.35:
                    cut_candidates.append(round(float(motion_times[i]), 3))
        cut_candidates = cut_candidates[:120]

    windows: list[dict[str, Any]] = []
    count = max(1, int(math.ceil(duration / window_seconds)))
    for i in range(count):
        start = i * window_seconds
        end = min(duration, start + window_seconds)
        if end - start <= 1e-6:
            break
        inds = [j for j, t in enumerate(motion_times) if start <= t < end]
        mv = [motion[j] for j in inds]
        audio_val = audio_db[i] if i < len(audio_db) else None
        mean_motion = round(float(np.mean(mv)), 4) if mv else 0.0
        peak_motion = round(float(max(mv)), 4) if mv else 0.0
        # Scores are mean absolute luma change on a 160x90 proxy.  Calibrated
        # against real and synthetic footage: thin-limb motion is small in
        # absolute pixels, so thresholds must stay low to be useful.
        if mean_motion >= 0.009:
            level = "high"
        elif mean_motion >= 0.004:
            level = "medium"
        elif mean_motion >= 0.001:
            level = "low"
        else:
            level = "still"
        windows.append(
            {
                "start": round(start, 3),
                "end": round(end, 3),
                "motion_mean": mean_motion,
                "motion_peak": peak_motion,
                "motion_level": level,
                "audio_db": audio_val,
                "quiet": (audio_val is not None and audio_val < silence_db),
            }
        )

    quiet_intervals: list[dict[str, float]] = []
    if audio_db:
        run_start: float | None = None
        for i, value in enumerate(audio_db):
            t = i * window_seconds
            if value < silence_db:
                if run_start is None:
                    run_start = t
            elif run_start is not None:
                quiet_intervals.append({"start": round(run_start, 3), "end": round(t, 3), "duration": round(t - run_start, 3)})
                run_start = None
        if run_start is not None:
            quiet_intervals.append(
                {"start": round(run_start, 3), "end": round(duration, 3), "duration": round(max(0.0, duration - run_start), 3)}
            )

    sheets = _make_contact_sheets(
        path,
        out_dir,
        project_dir / ".tmp" / f"analyze_{video['video_id']}",
        video_id=video["video_id"],
        filename=video["filename"],
        duration=duration,
        sample_fps=sample_fps,
        cols=cols,
        rows=rows,
        thumb_width=thumb_width,
    )
    signals = {
        "schema_version": 1,
        "video_id": video["video_id"],
        "filename": video["filename"],
        "duration": duration,
        "has_audio": has_audio,
        "created_at": now_iso(),
        "sampling": {
            "motion_fps": motion_fps,
            "audio_window_seconds": window_seconds,
            "contact_sheet_fps": sample_fps,
            "contact_sheet_grid": [cols, rows],
            "contact_sheet_thumb_width": thumb_width,
            "silence_threshold_db": silence_db,
        },
        "summary": {
            "motion_mean": round(float(np.mean(motion)), 5) if motion else 0.0,
            "motion_peak": round(float(np.max(motion)), 5) if motion else 0.0,
            "brightness_mean": round(float(np.mean(brightness)), 4) if brightness else 0.0,
            "audio_mean_db": round(mean_db, 2) if audio_db else None,
            "quiet_seconds": round(sum(x["duration"] for x in quiet_intervals), 3),
            "window_counts": {k: sum(1 for w in windows if w["motion_level"] == k) for k in ("still", "low", "medium", "high")},
        },
        "cut_candidates": cut_candidates,
        "quiet_intervals": quiet_intervals,
        "activity_windows": windows,
        "motion_curve": [[round(motion_times[i], 3), motion[i]] for i in range(len(motion))],
        "audio_db_curve": [[round(i * window_seconds, 3), v] for i, v in enumerate(audio_db)],
        "contact_sheets": sheets,
    }
    write_json(out_dir / "signals.json", signals)
    return signals


def analyze_project(
    project_dir: Path,
    *,
    video_ids: list[str] | None = None,
    sample_fps: float = 1.0,
    motion_fps: float = 4.0,
    window_seconds: float = 0.5,
    silence_db: float = -45.0,
) -> list[dict[str, Any]]:
    index = load_index(project_dir)
    wanted = set(video_ids or [])
    if wanted:
        unknown = wanted - {v["video_id"] for v in index["videos"]}
        if unknown:
            raise ActionCutError(f"未知 video_id：{', '.join(sorted(unknown))}")
    results = []
    for video in index["videos"]:
        if wanted and video["video_id"] not in wanted:
            continue
        results.append(
            analyze_video(
                project_dir,
                video,
                sample_fps=sample_fps,
                motion_fps=motion_fps,
                window_seconds=window_seconds,
                silence_db=silence_db,
            )
        )
    return results


def inspect_range(
    project_dir: Path,
    video_id: str,
    start: float,
    end: float,
    *,
    interval: float = 1.0,
    cols: int = 4,
    rows: int = 3,
    thumb_width: int = 480,
) -> dict[str, Any]:
    """Create dense, timestamped contact sheets for one source time range.

    Use this after the coarse scout to inspect handwriting strokes, character
    boundaries, arrows, underlines, gluing and page turns without re-decoding
    or overwriting the whole-video scout sheets.
    """
    project_dir = Path(project_dir).resolve()
    index = load_index(project_dir)
    video = next((v for v in index["videos"] if v["video_id"] == video_id), None)
    if video is None:
        raise ActionCutError(f"未知 video_id：{video_id}")
    duration = float(video["duration"])
    if not (0 <= start < end <= duration + 0.001) or interval <= 0:
        raise ActionCutError(f"范围需满足 0 ≤ start < end ≤ {duration:.3f}s，且 interval > 0。")
    end = min(end, duration)
    tag = f"{int(round(start * 1000)):06d}-{int(round(end * 1000)):06d}_{interval:g}s"
    out_dir = project_dir / "analysis" / video_id / "ranges" / tag
    if out_dir.exists():
        shutil.rmtree(out_dir, ignore_errors=True)
    sheets = _make_contact_sheets(
        Path(video["path"]),
        out_dir,
        project_dir / ".tmp" / f"range_{video_id}_{uuid.uuid4().hex}",
        video_id=video_id,
        filename=f"{video['filename']} · 细查 {start:.3f}–{end:.3f}s",
        duration=end - start,
        sample_fps=1.0 / interval,
        cols=cols,
        rows=rows,
        thumb_width=thumb_width,
        start_offset=start,
        clip_start=start,
        clip_duration=end - start,
    )
    meta = {
        "schema_version": 1,
        "video_id": video_id,
        "filename": video["filename"],
        "start": start,
        "end": end,
        "interval": interval,
        "created_at": now_iso(),
        "sheets": [{"file": str((out_dir / s["file"]).relative_to(project_dir)).replace("\\", "/"), **s} for s in sheets],
    }
    write_json(out_dir / "range.json", meta)
    return meta


def extract_still(project_dir: Path, video_id: str, at: float, out_path: Path) -> Path:
    index = load_index(project_dir)
    video = next((v for v in index["videos"] if v["video_id"] == video_id), None)
    if video is None:
        raise ActionCutError(f"未知 video_id：{video_id}")
    if at < 0 or at >= float(video["duration"]):
        raise ActionCutError(f"--at 超出视频时长 0–{video['duration']}s")
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    run_process(
        [
            find_ffmpeg(),
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-ss",
            f"{at:.3f}",
            "-i",
            video["path"],
            "-frames:v",
            "1",
            "-vf",
            "scale='min(1280,iw)':-2:flags=lanczos",
            "-q:v",
            "2",
            str(out_path),
        ]
    )
    return out_path
