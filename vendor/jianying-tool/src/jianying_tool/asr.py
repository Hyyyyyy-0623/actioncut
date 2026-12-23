"""Offline speech-to-text, so a rough cut can get subtitles without a network.

Pairs with the existing ``subtitle --srt`` import: this produces the SRT.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


class ASRError(RuntimeError):
    """faster-whisper is unavailable or the media has no usable audio."""


@dataclass
class Utterance:
    start: float
    end: float
    text: str


def transcribe(
    media: Path,
    *,
    model: str = "small",
    language: str | None = None,
    initial_prompt: str | None = None,
    vad: bool = True,
    device: str = "cpu",
    compute_type: str = "int8",
) -> tuple[list[Utterance], str]:
    """-> (utterances, detected_language)"""
    if not media.is_file():
        raise FileNotFoundError(f"media not found: {media}")
    try:
        from faster_whisper import WhisperModel
    except ModuleNotFoundError as exc:
        from .tts import install_hint
        raise ASRError("faster-whisper is not installed; " + install_hint("asr")) from exc

    engine = WhisperModel(model, device=device, compute_type=compute_type)
    segments, info = engine.transcribe(
        str(media),
        language=language,
        initial_prompt=initial_prompt,
        word_timestamps=False,
        vad_filter=vad,
        # Music-only stretches make the default threshold drop real speech on
        # footage shot on set; a higher one keeps it.
        no_speech_threshold=0.9 if not vad else 0.6,
        beam_size=1,
    )
    utterances = [Utterance(start=s.start, end=s.end, text=s.text.strip())
                  for s in segments if s.text.strip()]
    return utterances, info.language


def to_srt(utterances: Iterable[Utterance], *, offset: float = 0.0) -> str:
    def stamp(seconds: float) -> str:
        milliseconds = max(0, int(round(seconds * 1000)))
        hours, rest = divmod(milliseconds, 3_600_000)
        minutes, rest = divmod(rest, 60_000)
        secs, millis = divmod(rest, 1000)
        return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"

    blocks = []
    for index, utterance in enumerate(utterances, start=1):
        blocks.append(f"{index}\n{stamp(utterance.start + offset)} --> "
                      f"{stamp(utterance.end + offset)}\n{utterance.text}\n")
    return "\n".join(blocks)
