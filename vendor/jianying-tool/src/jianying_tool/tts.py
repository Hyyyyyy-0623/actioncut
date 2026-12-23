"""Voiceover synthesis for a draft script.

Two engines, chosen automatically:

* ``edge`` -- Microsoft's neural voices through the Edge read-aloud endpoint.
  Best quality, needs network, and is unofficial: Microsoft has broken it
  before and can rate-limit it without warning.
* ``piper`` -- a self-hosted ONNX voice. Purely CPU, fully offline, and cannot
  be revoked. Less expressive, but it is the safety net.

``engine="auto"`` probes ``edge`` once and falls back to ``piper`` for the whole
run, so a 403 cannot leave you with a half-narrated draft.
"""
from __future__ import annotations

import asyncio
import gc
import json
import os
import re
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path

DEFAULT_EDGE_VOICE = "en-US-GuyNeural"
DEFAULT_PIPER_MODEL = "en_US-libritts_r-medium"
DEFAULT_PIPER_SPEAKER = 0

_TIMESTAMP = re.compile(r"^(\d+):(\d+(?:\.\d+)?)\s+")

# Any CJK ideograph. Only ever used to explain an empty reply, never to pick a
# voice -- the voice stays the caller's choice.
_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


class TTSError(RuntimeError):
    """No configured engine could synthesise the text."""


@dataclass
class Cue:
    text: str
    start: float | None = None   # None -> lay out sequentially
    duration: float | None = None


def piper_voice_dir() -> Path:
    configured = os.environ.get("PIPER_VOICE_DIR")
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parent.parent / "piper-voices"


def parse_script(path: Path) -> list[Cue]:
    """One cue per line; an optional ``MM:SS.s`` prefix pins its start time."""
    if not path.is_file():
        raise FileNotFoundError(f"script not found: {path}")
    cues: list[Cue] = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        start = None
        match = _TIMESTAMP.match(line)
        if match:
            start = int(match.group(1)) * 60 + float(match.group(2))
            line = line[match.end():].strip()
            if not line:
                continue
        cues.append(Cue(text=line, start=start))
    if not cues:
        raise ValueError(f"script has no usable lines: {path}")
    return cues


def install_hint(extra: str) -> str:
    """How to add an optional extra, for however jianying itself was installed.

    Telling someone to ``pip install edge-tts`` is wrong advice for a uv-managed
    tool: it lands in an environment uv owns and the next ``uv tool upgrade``
    discards it. Both routes are named so the message fits either install.
    """
    return ('install the "%(x)s" extra:\n'
            '    pip install "jianying-tool[%(x)s]"\n'
            '    uv tool install "jianying-tool[%(x)s]" --force   '
            '# if jianying came from `uv tool install`' % {"x": extra})


def no_audio_hint(text: str, voice: str) -> str:
    """Explain edge-tts's silent failure on a voice/text language mismatch.

    The service ends the stream with ``NoAudioReceived`` and says nothing about
    why. An English voice handed Chinese text is the usual cause -- it comes
    back empty rather than erroring, so all the caller sees is a bare service
    error where the fix was one flag.
    """
    locale = voice.split("-")[0].lower() if "-" in voice else ""
    if locale == "zh" or not _CJK.search(text):
        problem = (f"voice {voice} returned nothing for this text; "
                   "the service can also go quiet when it rate-limits")
    else:
        problem = (f"the text is Chinese but the voice is {voice} "
                   f"({locale or 'unknown locale'}); pick a Chinese voice, for example "
                   "zh-CN-XiaoxiaoNeural (女) or zh-CN-YunxiNeural (男)")
    return (f"edge-tts returned no audio: {problem}. "
            "A voice whose language does not match the script yields an empty stream "
            "instead of an error. For the full voice list, run edge-tts's own "
            "`--list-voices` in whichever environment has edge-tts installed.")


def _require(module: str, hint: str):
    try:
        return __import__(module)
    except ModuleNotFoundError as exc:
        raise TTSError(f"{module} is not installed; {hint}") from exc


def _run(coro):
    """Run a coroutine, collecting edge-tts's leaked session before shutdown.

    ``edge_tts.Communicate`` opens an aiohttp session and exposes no way to
    close it, so it survives until the interpreter reclaims it -- and by then
    aiohttp prints "Unclosed client session" to stderr, next to whatever
    actually went wrong. Collecting it here, while the loop is still alive,
    keeps stderr meaningful. Every other message still goes to the default
    handler, so real failures are unaffected.
    """
    loop = asyncio.new_event_loop()

    def quiet(_loop, context):
        message = str(context.get("message", ""))
        if "Unclosed client session" in message or "Task was destroyed" in message:
            return
        _loop.default_exception_handler(context)

    loop.set_exception_handler(quiet)
    try:
        return loop.run_until_complete(coro)
    finally:
        try:
            gc.collect()
            pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            gc.collect()
        except Exception:
            pass                      # cleanup must never mask the real result
        finally:
            loop.close()


def synth_edge(text: str, destination: Path, *, voice: str, rate: str = "+0%",
               pitch: str = "+0Hz") -> None:
    edge_tts = _require("edge_tts", install_hint("tts"))
    from edge_tts.exceptions import NoAudioReceived

    try:
        _run(edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).save(str(destination)))
    except NoAudioReceived as exc:
        # A save that got no audio still leaves a zero-byte file, which the
        # caller would read as a cue and lay into the draft as silence.
        destination.unlink(missing_ok=True)
        raise TTSError(no_audio_hint(text, voice)) from exc


def edge_available(voice: str) -> bool:
    edge_tts = _require("edge_tts", install_hint("tts"))

    async def probe() -> bool:
        async for chunk in edge_tts.Communicate("ok", voice).stream():
            if chunk.get("type") == "audio":
                return True
        return False

    try:
        return _run(probe()) is True
    except Exception:
        return False


def piper_ready_error(model: str) -> str | None:
    """Why the offline engine cannot run, or ``None`` when it is usable.

    Resolved up front so a missing fallback fails before the first cue rather
    than partway through a script.
    """
    try:
        __import__("piper")
    except ModuleNotFoundError:
        return ("piper is not installed, so the offline fallback is unavailable; "
                + install_hint("tts-offline"))
    model_path = piper_voice_dir() / f"{model}.onnx"
    if not model_path.is_file():
        return (f"piper model not found: {model_path}. Set PIPER_VOICE_DIR to the directory "
                f"holding {model}.onnx, or fetch one with: "
                f"python -m piper.download_voices {model} --data-dir {piper_voice_dir()}")
    return None


def synth_piper(text: str, destination: Path, *, model: str, speaker: int | None) -> None:
    problem = piper_ready_error(model)
    if problem:
        raise TTSError(problem)
    from piper import PiperVoice
    from piper.config import SynthesisConfig

    voice = PiperVoice.load(str(piper_voice_dir() / f"{model}.onnx"))
    config = SynthesisConfig(speaker_id=speaker) if speaker is not None else None
    with wave.open(str(destination), "wb") as handle:
        voice.synthesize_wav(text, handle, syn_config=config)
    _to_48k_stereo(destination)


def _to_48k_stereo(path: Path) -> None:
    """剪映 is happiest with the shape its own voiceover files use."""
    ffmpeg = os.environ.get("FFMPEG") or "ffmpeg"
    temporary = path.with_suffix(".48k.wav")
    try:
        subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(path), "-ar", "48000",
                        "-ac", "2", "-c:a", "pcm_s16le", str(temporary)],
                       check=True)
    except (OSError, subprocess.CalledProcessError):
        return          # keep the original if ffmpeg is unavailable
    temporary.replace(path)


def media_duration(path: Path) -> float:
    """Seconds of an audio/video file, via the media framework already in use."""
    try:
        import pymediainfo
        info = pymediainfo.MediaInfo.parse(str(path))
    except Exception:
        return 0.0
    for track in list(info.audio_tracks or []) + list(info.general_tracks or []):
        duration = getattr(track, "duration", None)
        if duration:
            return float(duration) / 1000.0
    return 0.0


class Engine:
    """Resolves which engine to use, then synthesises with it."""

    def __init__(self, *, requested: str = "auto", voice: str = DEFAULT_EDGE_VOICE,
                 rate: str = "+0%", pitch: str = "+0Hz", model: str = DEFAULT_PIPER_MODEL,
                 speaker: int | None = DEFAULT_PIPER_SPEAKER):
        self.voice = voice
        self.rate = rate
        self.pitch = pitch
        self.model = model
        self.speaker = speaker
        self.name = requested
        if requested == "auto":
            self.name = "edge" if edge_available(voice) else "piper"
        if self.name == "piper":
            problem = piper_ready_error(model)
            if problem:
                raise TTSError(problem)

    def synth(self, text: str, destination: Path) -> None:
        if self.name == "edge":
            synth_edge(text, destination, voice=self.voice, rate=self.rate, pitch=self.pitch)
        else:
            synth_piper(text, destination, model=self.model, speaker=self.speaker)


def add_voiceover(
    root: Path,
    draft: str,
    script: Path,
    *,
    track: str = "bgm",
    engine: str = "auto",
    voice: str = DEFAULT_EDGE_VOICE,
    rate: str = "+0%",
    pitch: str = "+0Hz",
    model: str = DEFAULT_PIPER_MODEL,
    speaker: int | None = DEFAULT_PIPER_SPEAKER,
    volume: float = 1.0,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    gap: float = 0.35,
    subtitles: bool = False,
    subtitle_track: str = "subtitle",
) -> dict:
    """Synthesise every cue and place it on the draft's audio track."""
    import shutil
    import tempfile

    from .edit import add_srt_subtitles, append_audio

    cues = parse_script(script)
    resolved = Engine(requested=engine, voice=voice, rate=rate, pitch=pitch,
                      model=model, speaker=speaker)
    workdir = Path(tempfile.mkdtemp(prefix="jianying-vo-"))
    suffix = ".mp3" if resolved.name == "edge" else ".wav"
    rows: list[tuple[str, float, float]] = []
    cursor = 0.0
    try:
        for index, cue in enumerate(cues):
            clip = workdir / f"cue{index:03d}{suffix}"
            resolved.synth(cue.text, clip)
            duration = media_duration(clip)
            start = cursor if cue.start is None else cue.start
            append_audio(root, draft, clip, track_name=track, target_start=start,
                         volume=volume,
                         fade_in=fade_in if index == 0 else 0,
                         fade_out=fade_out if index == len(cues) - 1 else 0)
            rows.append((cue.text, start, start + duration))
            cursor = start + duration + gap
        if subtitles:
            srt = workdir / "voiceover.srt"
            srt.write_text(srt_from_cues(rows), encoding="utf-8")
            add_srt_subtitles(root, draft, srt, track_name=subtitle_track)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return {
        "draft": str((root / draft).resolve()),
        "engine": resolved.name,
        "voice": voice if resolved.name == "edge" else f"{model}#{speaker}",
        "cues": len(rows),
        "duration": round(rows[-1][2], 3) if rows else 0.0,
        "subtitles": bool(subtitles),
        "timings": [{"text": text, "start": round(start, 3), "end": round(end, 3)}
                    for text, start, end in rows],
    }


def rel_to_project(path: Path, project_root: Path | None) -> str | None:
    if project_root is None:
        return None
    try:
        return path.resolve().relative_to(project_root.expanduser().resolve()).as_posix()
    except ValueError:
        return None


def synthesize_to_dir(
    script: Path,
    out_dir: Path,
    *,
    engine: str = "auto",
    voice: str = DEFAULT_EDGE_VOICE,
    rate: str = "+0%",
    pitch: str = "+0Hz",
    model: str = DEFAULT_PIPER_MODEL,
    speaker: int | None = DEFAULT_PIPER_SPEAKER,
    gap: float = 0.35,
    project_root: Path | None = None,
) -> dict:
    """Synthesise every cue into standalone files instead of a draft.

    The draft path writes narration straight into a Jianying draft, which is no
    use to another backend. This leaves the audio and an SRT on disk so ChatCut
    or a rendered composition can use the same voices without paying a
    per-character generator.
    """
    cues = parse_script(script)
    resolved = Engine(requested=engine, voice=voice, rate=rate, pitch=pitch,
                      model=model, speaker=speaker)
    out_dir = out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = ".mp3" if resolved.name == "edge" else ".wav"
    rows: list[tuple[str, float, float]] = []
    entries: list[dict] = []
    cursor = 0.0
    for index, cue in enumerate(cues, start=1):
        target = out_dir / f"cue-{index:03d}{suffix}"
        resolved.synth(cue.text, target)
        duration = media_duration(target)
        start = cursor if cue.start is None else cue.start
        rows.append((cue.text, start, start + duration))
        entries.append({
            "file": target.name,
            "file_path": target.as_posix(),
            "file_relative": rel_to_project(target, project_root),
            "text": cue.text,
            "start_seconds": round(start, 3),
            "end_seconds": round(start + duration, 3),
            "duration_seconds": round(duration, 3),
        })
        cursor = start + duration + gap
    srt = out_dir / "voiceover.srt"
    srt.write_text(srt_from_cues(rows), encoding="utf-8")
    manifest = {
        "schema_version": "1.0",
        "kind": "jianying voiceover (standalone)",
        "engine": resolved.name,
        "voice": voice if resolved.name == "edge" else f"{model}#{speaker}",
        "gap_seconds": gap,
        "srt": srt.name,
        "cues": entries,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "out_dir": out_dir.as_posix(),
        "out_dir_relative": rel_to_project(out_dir, project_root),
        "engine": resolved.name,
        "voice": manifest["voice"],
        "cues": len(entries),
        "duration": round(rows[-1][2], 3) if rows else 0.0,
        "files": entries,
        "srt": srt.as_posix(),
        "srt_relative": rel_to_project(srt, project_root),
        "manifest": (out_dir / "manifest.json").as_posix(),
    }


def srt_from_cues(cues: list[tuple[str, float, float]]) -> str:
    """cues: (text, start_seconds, end_seconds)"""

    def stamp(seconds: float) -> str:
        milliseconds = max(0, int(round(seconds * 1000)))
        hours, rest = divmod(milliseconds, 3_600_000)
        minutes, rest = divmod(rest, 60_000)
        secs, millis = divmod(rest, 1000)
        return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"

    blocks = []
    for index, (text, start, end) in enumerate(cues, start=1):
        blocks.append(f"{index}\n{stamp(start)} --> {stamp(end)}\n{text}\n")
    return "\n".join(blocks)
