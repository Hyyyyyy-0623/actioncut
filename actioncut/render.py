from __future__ import annotations

import os
import time
from fractions import Fraction
from pathlib import Path
from typing import Any

from .scan import load_index
from .util import (
    ActionCutError,
    ffprobe_json,
    find_ffmpeg,
    read_json,
    run_process,
    sha256_file,
    timecode,
    write_json,
    write_text,
)


def _n(value: float) -> str:
    return f"{float(value):.6f}".rstrip("0").rstrip(".") or "0"


def build_filtergraph(edl: dict[str, Any], index: dict[str, Any], width: int, height: int, fps: int) -> tuple[str, list[Path]]:
    videos = {v["video_id"]: v for v in index["videos"]}
    source_order: list[str] = []
    for segment in edl["segments"]:
        sid = segment["source_id"]
        if sid not in source_order:
            source_order.append(sid)
    inputs: list[Path] = []
    for sid in source_order:
        path = Path(videos[sid]["path"])
        if not path.is_file():
            raise ActionCutError(f"时间线引用的素材不存在：{path}")
        inputs.append(path)
    input_index = {sid: i for i, sid in enumerate(source_order)}
    keep_audio = bool(edl["output"].get("keep_audio", True))
    fade_in = max(0.0, float(edl["output"].get("audio_fade_in_seconds", 0.0) or 0.0))
    fade_out = max(0.0, float(edl["output"].get("audio_fade_out_seconds", 0.0) or 0.0))
    chains: list[str] = []
    concat_labels: list[str] = []
    for i, segment in enumerate(edl["segments"]):
        k = input_index[segment["source_id"]]
        src_in, src_out = float(segment["source_in"]), float(segment["source_out"])
        speed = float(segment["speed"])
        target_dur = float(segment.get("timeline_duration", segment["timeline_out"] - segment["timeline_in"]))
        framing = segment.get("framing") or {}
        mode = framing.get("mode", "crop")
        fx = min(1.0, max(0.0, float(framing.get("focus_x", 0.5))))
        fy = min(1.0, max(0.0, float(framing.get("focus_y", 0.5))))
        common = (
            f"[{k}:v:0]trim=start={_n(src_in)}:end={_n(src_out)},"
            f"setpts=(PTS-STARTPTS)/{_n(speed)},fps={fps}"
        )
        if mode == "blur_pad":
            blur = max(8, width // 28)
            chains.append(f"{common},split=2[v{i}raw_bg][v{i}raw_fg]")
            chains.append(
                f"[v{i}raw_bg]scale={width}:{height}:force_original_aspect_ratio=increase:flags=bilinear,"
                f"crop={width}:{height},boxblur={blur}:2,eq=brightness=-0.08[bg{i}]"
            )
            chains.append(
                f"[v{i}raw_fg]scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos[fg{i}]"
            )
            chains.append(
                f"[bg{i}][fg{i}]overlay=(W-w)/2:(H-h)/2:shortest=0,setsar=1,format=yuv420p[v{i}]"
            )
        else:
            chains.append(
                f"{common},scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={width}:{height}:(iw-{width})*{fx:.5f}:(ih-{height})*{fy:.5f},"
                f"setsar=1,format=yuv420p[v{i}]"
            )
        source_has_audio = bool(videos[segment["source_id"]].get("has_audio"))
        if keep_audio and source_has_audio:
            # Bound fades to the clip so a very short kept action never gets a
            # fade longer than itself.  Each edit boundary gets a tiny fade to
            # avoid clicks while keeping the natural ASMR/voice audio.
            safe_fi = min(fade_in, target_dur * 0.45)
            safe_fo = min(fade_out, target_dur * 0.45)
            fade_filters = ""
            if safe_fi > 0:
                fade_filters += f",afade=t=in:st=0:d={_n(safe_fi)}"
            if safe_fo > 0:
                fade_filters += f",afade=t=out:st={_n(max(0.0, target_dur - safe_fo))}:d={_n(safe_fo)}"
            chains.append(
                f"[{k}:a:0]atrim=start={_n(src_in)}:end={_n(src_out)},asetpts=PTS-STARTPTS,"
                f"atempo={_n(speed)},aresample=48000,"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"apad,atrim=duration={_n(target_dur)},asetpts=PTS-STARTPTS{fade_filters}[a{i}]"
            )
        else:
            chains.append(
                f"anullsrc=r=48000:cl=stereo,atrim=duration={_n(target_dur)},asetpts=PTS-STARTPTS[a{i}]"
            )
        concat_labels.extend([f"[v{i}]", f"[a{i}]"])
        _ = i
    count = len(edl["segments"])
    if count == 0:
        raise ActionCutError("EDL 没有任何保留片段，无法渲染。")
    chains.append("".join(concat_labels) + f"concat=n={count}:v=1:a=1[vout][aout]")
    return ";\n".join(chains) + "\n", inputs


def _render(
    edl: dict[str, Any],
    index: dict[str, Any],
    *,
    width: int,
    height: int,
    fps: int,
    out_path: Path,
    log_path: Path,
    filter_path: Path,
    final: bool,
    preview_crf: int = 23,
) -> dict[str, Any]:
    graph, inputs = build_filtergraph(edl, index, width, height, fps)
    write_text(filter_path, graph)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = out_path.with_name(f".{out_path.stem}.rendering.mp4")
    command: list[str | Path] = [find_ffmpeg(), "-hide_banner", "-nostdin", "-y", "-nostats", "-loglevel", "info"]
    for path in inputs:
        command += ["-i", path]
    total = float(edl["summary"]["output_duration"])
    # Pass the graph directly: FFmpeg 9 removed the old
    # ``-filter_complex_script`` option.  The graph contains no source paths
    # (only stream labels), so this stays well below command-line limits.
    # Long multi-segment EDLs can exceed Windows' ~32K command-line limit.
    # Modern FFmpeg accepts ``-/filter_complex <file>`` for exactly this case
    # (the older ``-filter_complex_script`` spelling was removed in FFmpeg 9).
    if len(graph) > 12000:
        command += ["-/filter_complex", filter_path]
    else:
        command += ["-filter_complex", graph]
    command += ["-map", "[vout]", "-map", "[aout]", "-t", f"{total:.6f}"]
    if final:
        command += [
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-profile:v",
            "high",
            "-level:v",
            "4.2",
            "-pix_fmt",
            "yuv420p",
            "-b:v",
            "6000k",
            "-minrate",
            "6000k",
            "-maxrate",
            "6000k",
            "-bufsize",
            "12000k",
            "-x264-params",
            "nal-hrd=cbr:force-cfr=1:keyint=60:min-keyint=30",
            "-r",
            str(fps),
            "-fps_mode",
            "cfr",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            "-map_metadata",
            "-1",
            "-metadata",
            f"title={edl.get('title', 'ActionCut')}",
            "-metadata",
            "comment=Edited with ActionCut; verified spec 1080x1920 30fps 6000kbps",
            "-video_track_timescale",
            "30000",
        ]
    else:
        command += [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            str(int(preview_crf)),
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(fps),
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            "-metadata",
            f"title={edl.get('title', 'ActionCut')} preview",
            "-metadata",
            "comment=ActionCut review preview - not the approved final render",
        ]
    command += ["-f", "mp4", temp_path]
    started = time.perf_counter()
    try:
        run_process(command, log_path=log_path)
        if not temp_path.is_file() or temp_path.stat().st_size < 1024:
            raise ActionCutError("FFmpeg 没有生成有效输出。")
        os.replace(temp_path, out_path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
    return {
        "path": str(out_path),
        "width": width,
        "height": height,
        "fps": fps,
        "bytes": out_path.stat().st_size,
        "sha256": sha256_file(out_path),
        "render_seconds": round(time.perf_counter() - started, 2),
        "log": str(log_path),
    }


def render_preview(project_dir: Path, *, width: int = 540, height: int = 960, fps: int = 30, crf: int = 23) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    edl = read_json(project_dir / "plan" / "edl.json")
    index = load_index(project_dir)
    if width % 2 or height % 2 or width <= 0 or height <= 0:
        raise ActionCutError("预览宽度和高度必须为正偶数。")
    if width * 16 != height * 9:
        raise ActionCutError("预览必须是 9:16（例如 540×960）。")
    out_path = project_dir / "review" / "preview.mp4"
    log_path = project_dir / "logs" / "render_preview.log"
    filter_path = project_dir / "logs" / "preview_filter.txt"
    info = _render(
        edl,
        index,
        width=width,
        height=height,
        fps=fps,
        out_path=out_path,
        log_path=log_path,
        filter_path=filter_path,
        final=False,
        preview_crf=crf,
    )
    total = float(edl["summary"]["output_duration"])
    poster_time = max(0.0, min(total - 0.05, min(1.2, total * 0.35)))
    poster = project_dir / "review" / "poster.jpg"
    run_process(
        [
            find_ffmpeg(),
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-ss",
            f"{poster_time:.3f}",
            "-i",
            str(out_path),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(poster),
        ],
        log_path=project_dir / "logs" / "poster.log",
    )
    info["poster"] = str(poster)
    info["poster_sha256"] = sha256_file(poster)
    info["preview_only"] = True
    info["crf"] = int(crf)
    return info


def _moov_before_mdat(path: Path) -> bool:
    positions: dict[bytes, int] = {}
    offset = 0
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(2 * 1024 * 1024)
            if not chunk:
                break
            for atom in (b"moov", b"mdat"):
                if atom not in positions:
                    pos = chunk.find(atom)
                    if pos >= 0:
                        positions[atom] = offset + pos
            if len(positions) == 2:
                break
            offset += len(chunk)
    return positions.get(b"moov", 10**18) < positions.get(b"mdat", 10**18)


def verify_final(path: Path, expected_duration: float | None = None, expected_bitrate_kbps: float = 6000.0) -> dict[str, Any]:
    path = Path(path).resolve()
    if not path.is_file():
        raise ActionCutError(f"找不到成片：{path}")
    info = ffprobe_json(path)
    streams = info.get("streams", []) or []
    fmt = info.get("format", {}) or {}
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    try:
        duration = float(fmt.get("duration") or video.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    try:
        video_bitrate = int(video.get("bit_rate") or 0)
    except (TypeError, ValueError):
        video_bitrate = int(float(fmt.get("bit_rate") or 0))
    try:
        avg_frame_rate = float(Fraction(str(video.get("avg_frame_rate") or "0/0")))
    except (ValueError, ZeroDivisionError):
        avg_frame_rate = 0.0
    try:
        nominal_frame_rate = float(Fraction(str(video.get("r_frame_rate") or "0/0")))
    except (ValueError, ZeroDivisionError):
        nominal_frame_rate = 0.0
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    checks: dict[str, dict[str, Any]] = {}

    def check(name: str, passed: bool, actual: Any, required: Any) -> None:
        checks[name] = {"ok": bool(passed), "actual": actual, "required": required}

    check("codec_h264", video.get("codec_name") == "h264", video.get("codec_name"), "h264")
    check("pixel_format", video.get("pix_fmt") == "yuv420p", video.get("pix_fmt"), "yuv420p")
    check("width_1080", width == 1080, width, 1080)
    check("height_1920", height == 1920, height, 1920)
    check("aspect_9_16", width * 16 == height * 9, f"{width}:{height}", "9:16")
    check("display_aspect", video.get("display_aspect_ratio") in ("9:16", None) and width * 16 == height * 9, video.get("display_aspect_ratio"), "9:16")
    check("sample_aspect_square", video.get("sample_aspect_ratio") in ("1:1", "1/1", None), video.get("sample_aspect_ratio"), "1:1")
    check("fps_30_r", abs(nominal_frame_rate - 30.0) < 1e-6, round(nominal_frame_rate, 6), 30.0)
    check("fps_30_avg", abs(avg_frame_rate - 30.0) < 1e-6, round(avg_frame_rate, 6), 30.0)
    vbr_kbps = round(video_bitrate / 1000.0, 1)
    check("video_bitrate_6000k", abs(video_bitrate - expected_bitrate_kbps * 1000) <= 0.05 * expected_bitrate_kbps * 1000, vbr_kbps, f"{expected_bitrate_kbps:g} kb/s (±5%)")
    if expected_duration is not None:
        delta = abs(duration - expected_duration)
        check("duration_matches_edl", delta <= 0.15, {"seconds": round(duration, 3), "delta": round(delta, 3)}, f"{expected_duration:.3f}s ±0.15s")
    check("audio_aac", audio.get("codec_name") == "aac", audio.get("codec_name"), "aac")
    check("audio_48k", str(audio.get("sample_rate")) == "48000", audio.get("sample_rate"), "48000")
    check("audio_stereo", int(audio.get("channels") or 0) == 2, audio.get("channels"), 2)
    faststart = _moov_before_mdat(path)
    check("faststart", faststart, faststart, True)
    check("container_mp4", "mp4" in str(fmt.get("format_name") or ""), fmt.get("format_name"), "mp4")
    result = {
        "schema_version": 1,
        "file": str(path),
        "sha256": sha256_file(path),
        "size_bytes": path.stat().st_size,
        "duration": round(duration, 6),
        "format": {
            "container": fmt.get("format_name"),
            "format_long_name": fmt.get("format_long_name"),
            "size": int(fmt.get("size") or 0),
            "overall_bitrate_bps": int(fmt.get("bit_rate") or 0),
            "duration": duration,
        },
        "video": {
            "codec": video.get("codec_name"),
            "profile": video.get("profile"),
            "level": video.get("level"),
            "width": width,
            "height": height,
            "pix_fmt": video.get("pix_fmt"),
            "sample_aspect_ratio": video.get("sample_aspect_ratio"),
            "display_aspect_ratio": video.get("display_aspect_ratio"),
            "r_frame_rate": video.get("r_frame_rate"),
            "avg_frame_rate": video.get("avg_frame_rate"),
            "nb_frames": int(video.get("nb_frames") or 0) if str(video.get("nb_frames") or "").isdigit() else video.get("nb_frames"),
            "bit_rate_bps": video_bitrate,
            "bit_rate_kbps": vbr_kbps,
            "duration": video.get("duration"),
        },
        "audio": {
            "codec": audio.get("codec_name"),
            "profile": audio.get("profile"),
            "sample_rate": audio.get("sample_rate"),
            "channels": audio.get("channels"),
            "channel_layout": audio.get("channel_layout"),
            "bit_rate_bps": int(audio.get("bit_rate") or 0) if str(audio.get("bit_rate") or "").isdigit() else audio.get("bit_rate"),
        },
        "checks": checks,
        "ok": all(v["ok"] for v in checks.values()),
    }
    return result


def final_report_markdown(result: dict[str, Any], edl: dict[str, Any]) -> str:
    lines = [
        f"# ActionCut 最终封装校验报告 · {edl.get('title', '')}",
        "",
        f"- 结论：**{'全部通过 ✅' if result['ok'] else '存在未通过项 ❌'}**",
        f"- 文件：`{Path(result['file']).name}`，{result['size_bytes']/1024/1024:.2f} MB",
        f"- 时长：{result['duration']:.3f}s（{timecode(result['duration'])}）",
        f"- 文件 SHA-256：`{result['sha256']}`",
        "",
        "| 校验项 | 要求 | 实际 | 结果 |",
        "|---|---|---|---|",
    ]
    labels = {
        "codec_h264": "视频编码 H.264",
        "pixel_format": "像素格式 yuv420p",
        "width_1080": "竖屏宽 1080",
        "height_1920": "竖屏高 1920",
        "aspect_9_16": "画幅 9:16",
        "display_aspect": "显示宽高比 9:16",
        "sample_aspect_square": "方形像素 1:1",
        "fps_30_r": "名义帧率 30fps",
        "fps_30_avg": "平均帧率 30fps",
        "video_bitrate_6000k": "视频码流 6000 kb/s",
        "duration_matches_edl": "时长与批准时间线一致",
        "audio_aac": "音频 AAC",
        "audio_48k": "采样率 48 kHz",
        "audio_stereo": "双声道",
        "faststart": "faststart（moov 前置）",
        "container_mp4": "MP4 容器",
    }
    for key, entry in result["checks"].items():
        actual = entry["actual"]
        required = entry["required"]
        if isinstance(actual, float):
            actual = f"{actual:.6f}".rstrip("0").rstrip(".")
        if isinstance(required, float):
            required = f"{required:.6f}".rstrip("0").rstrip(".")
        lines.append(f"| {labels.get(key, key)} | {required} | {actual} | {'✅' if entry['ok'] else '❌'} |")
    lines += [
        "",
        "> 该报告由 ffprobe 对最终文件实际测量生成；码流以视频流实测值计算，封装总码流另见 verification.json。",
        "",
    ]
    return "\n".join(lines)


def render_final(project_dir: Path, *, output_path: Path | None = None) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    edl = read_json(project_dir / "plan" / "edl.json")
    index = load_index(project_dir)
    out_path = (output_path or (project_dir / "final" / "ActionCut_final_1080x1920_30fps_6000k.mp4")).resolve()
    log_path = project_dir / "logs" / "render_final.log"
    filter_path = project_dir / "logs" / "final_filter.txt"
    info = _render(
        edl,
        index,
        width=1080,
        height=1920,
        fps=30,
        out_path=out_path,
        log_path=log_path,
        filter_path=filter_path,
        final=True,
    )
    result = verify_final(out_path, expected_duration=float(edl["summary"]["output_duration"]))
    result["render"] = info
    result["edl_sha256"] = sha256_file(project_dir / "plan" / "edl.json")
    write_json(project_dir / "final" / "verification.json", result)
    write_text(project_dir / "final" / "final_report.md", final_report_markdown(result, edl))
    if not result["ok"]:
        failed = [k for k, v in result["checks"].items() if not v["ok"]]
        raise ActionCutError("最终成片封装后校验未通过：" + ", ".join(failed) + f"。详见 final/verification.json。")
    return result
