from __future__ import annotations

import argparse
import math
import plistlib
import subprocess
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .bundle import bundle_draft
from .inspect import (check_draft_store, diagnose_draft, inspect_draft, list_draft_resources,
                      list_drafts, list_text_decorations, to_json)
from .paths import draft_root, install_root
from .project import set_draft_cover
from .timeline import (add_track, delete_segment, delete_track, duplicate_segment, edit_segment,
                       move_segment, move_track, rename_track, set_segment_visibility, set_track_mute, shift_track,
                       split_segment)
from .visual import (KEYFRAME_PROPERTIES, add_track_effect, add_track_filter, edit_track_effect, attach_effect,
                     attach_mix_mode, clear_keyframes, clear_segment_effects, crop_segment, list_resources, remove_effect,
                     adjust_segment, set_keyframe, transform_segment)
from .advanced import (add_background, add_chroma, add_mask, attach_animation, attach_text_animation,
                       clear_segment_animations, edit_mask, remove_resource, set_project_settings)
from .text import append_text_segment, set_text_segment, style_text_segment
from .audio_effects import clear_audio_effects, edit_audio_effect, remove_audio_effect
from .frames import create_freeze_frame
from .control import ExportFailed, export_draft


def _report_draft_store(root: Path, *, as_json: bool) -> int:
    """Print the index-versus-disk check. Non-zero exit when something is wrong.

    The exit code is the point for a caller: a store with a name registered
    twice, or registered against a folder that is gone, will make a draft
    created under that name read as corrupted — so it should stop a script
    rather than scroll past in a log.
    """
    report = check_draft_store(root)
    if as_json:
        print(to_json(report))
        return 1 if report["errors"] else 0

    print(f"root       {report['root']}")
    print(f"index      {report['index_file']}")
    print(f"entries    {report['indexed']} registered, {report['reachable']} reachable"
          f"    folders in this root: {report['on_disk']}")
    if not report["problems"]:
        print("no disagreements between the index and the folders")
        return 0
    print()
    for problem in report["problems"]:
        mark = "ERROR" if problem["severity"] == "error" else "warn "
        print(f"{mark}  {problem['kind']:<16} {problem['detail']}")
    counts = ", ".join(f"{k}={v}" for k, v in sorted(report["counts"].items()))
    print(f"\n{report['errors']} error(s), {report['warnings']} warning(s)  ({counts})")
    return 1 if report["errors"] else 0


def _export_destination(args) -> tuple[Path | None, str | None]:
    """Where --output / --output-dir / --export-dir want the exported file.

    --output is the older spelling and accepts either a directory or a file
    path. A file path cannot be honoured to the letter, because the app writes
    the file itself once the title and the format are set — so it contributes
    its parent as the directory and its stem as the title, which lands the file
    where the caller asked for as long as the format matches the suffix.
    """
    directory = args.output_dir or args.export_dir
    title = args.title
    if args.output is not None:
        if args.output.suffix:
            directory = directory or args.output.parent
            title = title or args.output.stem
        else:
            directory = directory or args.output
    return directory, title


def _audio_parameter(value: str) -> tuple[int, float]:
    try:
        index_text, percent_text = value.split("=", 1)
        index, percent = int(index_text), float(percent_text)
        if index < 0 or not math.isfinite(percent) or not 0 <= percent <= 100:
            raise ValueError
        return index, percent
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use INDEX=VALUE, with a nonnegative index and a value from 0 to 100") from exc


def _installed_version(root: Path) -> str | None:
    if sys.platform == "darwin":
        plist = root / "Contents" / "Info.plist"
        try:
            with plist.open("rb") as file_obj:
                info = plistlib.load(file_obj)
        except (OSError, plistlib.InvalidFileException):
            return None
        value = info.get("CFBundleShortVersionString")
        return str(value) if value else None
    candidates = sorted(root.glob("*/JianyingPro.exe"), reverse=True)
    for exe in candidates:
        try:
            output = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", f"(Get-Item -LiteralPath '{exe}').VersionInfo.ProductVersion"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            continue
        if output:
            return output
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jianying", description="Inspect local Jianying Pro projects.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    probe = sub.add_parser("probe", help="Show detected installation and draft paths.")
    probe.add_argument("--json", action="store_true", dest="as_json")

    drafts = sub.add_parser("drafts", help="List local drafts, or check how the draft store is holding up.")
    drafts.add_argument("--root", type=Path, default=draft_root())
    drafts.add_argument("--json", action="store_true", dest="as_json")
    drafts.add_argument("--check", action="store_true",
                        help="Compare Jianying's draft index against the folders on disk and "
                             "report the disagreements. Read-only, so it is safe with the app "
                             "open — repairing the index while Jianying holds it in memory does "
                             "not stick.")

    inspect = sub.add_parser("inspect", help="Inspect a draft's timeline metadata.")
    inspect.add_argument("draft", type=Path)
    inspect.add_argument("--json", action="store_true", dest="as_json")

    doctor = sub.add_parser("doctor", help="Check draft references, timing, IDs, and local media.")
    doctor.add_argument("draft", type=Path)
    # Accepted for CLI consistency: these commands always emit JSON, but a
    # caller passing --json uniformly should not get "unrecognized arguments".
    doctor.add_argument("--json", action="store_true", help="Accepted for consistency; output is always JSON.")

    resources = sub.add_parser("media-resources", help="List material IDs, paths, and sticker resource IDs.")
    resources.add_argument("draft", type=Path)
    resources.add_argument("--kind", help="Material pool name, for example videos, audios, or stickers.")
    resources.add_argument("--json", action="store_true", help="Accepted for consistency; output is always JSON.")

    text_resources = sub.add_parser("text-resources", help="List text bubbles/effects found in local drafts.")
    text_resources.add_argument("--root", type=Path, default=draft_root())
    text_resources.add_argument("--query", default="")
    text_resources.add_argument("--limit", type=int, default=100)
    text_resources.add_argument("--json", action="store_true", dest="as_json")

    bundle = sub.add_parser("bundle", help="Copy a draft and package its local media.")
    bundle.add_argument("source", type=Path)
    bundle.add_argument("target", type=Path)

    create = sub.add_parser("create", help="Create a draft containing one video.")
    create.add_argument("--root", type=Path, default=draft_root())
    create.add_argument("--name", required=True)
    create.add_argument("--video", type=Path, required=True)
    create.add_argument("--duration", type=float)

    cover = sub.add_parser("set-cover", help="Set a draft card cover image.")
    cover.add_argument("--root", type=Path, default=draft_root())
    cover.add_argument("--draft", required=True)
    cover.add_argument("--image", type=Path, required=True)
    create.add_argument("--width", type=int, default=1920)
    create.add_argument("--height", type=int, default=1080)

    settings = sub.add_parser("project-settings", help="Change canvas size, aspect ratio, or frame rate.")
    settings.add_argument("--root", type=Path, default=draft_root())
    settings.add_argument("--draft", required=True)
    settings.add_argument("--width", type=int)
    settings.add_argument("--height", type=int)
    settings.add_argument("--ratio", help="Aspect ratio such as 16:9, 9:16, or 1:1.")
    settings.add_argument("--fps", type=float)

    subtitle = sub.add_parser("subtitle", help="Import an SRT file into a draft.")
    subtitle.add_argument("--root", type=Path, default=draft_root())
    subtitle.add_argument("--draft", required=True)
    subtitle.add_argument("--srt", type=Path, required=True)
    subtitle.add_argument("--track", default="subtitle")
    subtitle.add_argument("--offset", type=float, default=0)

    text_style = sub.add_parser("text-style", help="Edit text/subtitle style and placement.")
    text_style.add_argument("--root", type=Path, default=draft_root())
    text_style.add_argument("--draft", required=True)
    text_style.add_argument("--track", required=True)
    text_style.add_argument("--segment", type=int, default=0)
    text_style.add_argument("--color")
    text_style.add_argument("--size", type=float)
    text_style.add_argument("--opacity", type=float)
    text_style.add_argument("--bold", action=argparse.BooleanOptionalAction, default=None)
    text_style.add_argument("--italic", action=argparse.BooleanOptionalAction, default=None)
    text_style.add_argument("--underline", action=argparse.BooleanOptionalAction, default=None)
    text_style.add_argument("--x", type=float)
    text_style.add_argument("--y", type=float)
    text_style.add_argument("--stroke-color")
    text_style.add_argument("--stroke-width", type=float)
    text_style.add_argument("--stroke-opacity", type=float)
    text_style.add_argument("--no-stroke", action="store_true")
    text_style.add_argument("--background-color")
    text_style.add_argument("--background-opacity", type=float)
    text_style.add_argument("--background-round", type=float)
    text_style.add_argument("--background-height", type=float)
    text_style.add_argument("--background-width", type=float)
    text_style.add_argument("--background-x", type=float)
    text_style.add_argument("--background-y", type=float)
    text_style.add_argument("--no-background", action="store_true")
    text_style.add_argument("--shadow-color")
    text_style.add_argument("--shadow-opacity", type=float)
    text_style.add_argument("--shadow-diffuse", type=float)
    text_style.add_argument("--shadow-distance", type=float)
    text_style.add_argument("--shadow-angle", type=float)
    text_style.add_argument("--no-shadow", action="store_true")

    set_text = sub.add_parser("set-text", help="Replace the text of one subtitle/title segment.")
    set_text.add_argument("--root", type=Path, default=draft_root())
    set_text.add_argument("--draft", required=True)
    set_text.add_argument("--track", required=True)
    set_text.add_argument("--segment", type=int, default=0)
    set_text.add_argument("--text", required=True)

    append_text = sub.add_parser("append-text", help="Add a styled text/title segment.")
    append_text.add_argument("--root", type=Path, default=draft_root())
    append_text.add_argument("--draft", required=True)
    append_text.add_argument("--text", required=True)
    append_text.add_argument("--track", default="text")
    append_text.add_argument("--target-start", type=float, default=0)
    append_text.add_argument("--duration", type=float, default=3)
    append_text.add_argument("--color", default="#FFFFFF")
    append_text.add_argument("--size", type=float, default=8)
    append_text.add_argument("--opacity", type=float, default=1)
    append_text.add_argument("--bold", action="store_true")
    append_text.add_argument("--italic", action="store_true")
    append_text.add_argument("--x", type=float, default=0)
    append_text.add_argument("--y", type=float, default=0)
    append_text.add_argument("--align", choices=("left", "center", "right"), default="left")
    append_text.add_argument("--vertical", action="store_true")
    append_text.add_argument("--stroke-color")
    append_text.add_argument("--stroke-width", type=float)
    append_text.add_argument("--stroke-opacity", type=float, default=1)
    append_text.add_argument("--background-color")
    append_text.add_argument("--background-opacity", type=float, default=1)
    append_text.add_argument("--background-round", type=float, default=0)
    append_text.add_argument("--shadow-color")
    append_text.add_argument("--shadow-opacity", type=float, default=1)
    append_text.add_argument("--shadow-diffuse", type=float, default=15)
    append_text.add_argument("--shadow-distance", type=float, default=5)
    append_text.add_argument("--shadow-angle", type=float, default=-45)

    text_decoration = sub.add_parser("text-decoration", help="Attach a text bubble or text effect.")
    text_decoration.add_argument("--root", type=Path, default=draft_root())
    text_decoration.add_argument("--draft", required=True)
    text_decoration.add_argument("--track", required=True)
    text_decoration.add_argument("--segment", type=int, default=0)
    text_decoration.add_argument("--kind", choices=("bubble", "effect"), required=True)
    text_decoration.add_argument("--effect-id", required=True)
    text_decoration.add_argument("--resource-id")

    remove_text_decoration = sub.add_parser("remove-text-decoration", help="Remove a text bubble or text effect.")
    remove_text_decoration.add_argument("--root", type=Path, default=draft_root())
    remove_text_decoration.add_argument("--draft", required=True)
    remove_text_decoration.add_argument("--track", required=True)
    remove_text_decoration.add_argument("--segment", type=int, default=0)
    remove_text_decoration.add_argument("--material-id", required=True)

    edit_text_decoration = sub.add_parser("edit-text-decoration", help="Edit an existing text bubble or text effect.")
    edit_text_decoration.add_argument("--root", type=Path, default=draft_root())
    edit_text_decoration.add_argument("--draft", required=True)
    edit_text_decoration.add_argument("--track", required=True)
    edit_text_decoration.add_argument("--segment", type=int, default=0)
    edit_text_decoration.add_argument("--material-id", required=True)
    edit_text_decoration.add_argument("--kind", choices=("bubble", "effect"))
    edit_text_decoration.add_argument("--effect-id")
    edit_text_decoration.add_argument("--resource-id")

    replace = sub.add_parser("replace-video", help="Replace a named video material in a draft.")
    replace.add_argument("--root", type=Path, default=draft_root())
    replace.add_argument("--draft", required=True)
    replace.add_argument("--material", required=True, help="Existing material name, usually the original filename.")
    replace.add_argument("--material-id", help="Exact material id for native drafts when names are duplicated.")
    replace.add_argument("--video", type=Path, required=True)

    replace_image = sub.add_parser("replace-image", help="Replace a named photo material in a draft.")
    replace_image.add_argument("--root", type=Path, default=draft_root())
    replace_image.add_argument("--draft", required=True)
    replace_image.add_argument("--material", required=True, help="Existing photo material name.")
    replace_image.add_argument("--material-id", help="Exact material id when names are duplicated.")
    replace_image.add_argument("--image", type=Path, required=True)

    replace_audio = sub.add_parser("replace-audio", help="Replace a named audio material in a draft.")
    replace_audio.add_argument("--root", type=Path, default=draft_root())
    replace_audio.add_argument("--draft", required=True)
    replace_audio.add_argument("--material", required=True, help="Existing audio material name.")
    replace_audio.add_argument("--material-id", help="Exact material id when names are duplicated.")
    replace_audio.add_argument("--audio", type=Path, required=True)

    freeze = sub.add_parser("freeze-frame", help="Extract a source frame as an editable photo segment.")
    freeze.add_argument("--root", type=Path, default=draft_root())
    freeze.add_argument("--draft", required=True)
    freeze.add_argument("--track", required=True)
    freeze.add_argument("--segment", type=int, default=0)
    freeze.add_argument("--at", type=float, required=True, help="Seconds from the selected segment start.")
    freeze.add_argument("--duration", type=float, default=1.0)
    freeze.add_argument("--freeze-track", default="freeze_frame")
    freeze.add_argument("--target-start", type=float)

    export = sub.add_parser(
        "export",
        help="Export a draft through the Jianying desktop app (Windows/macOS).",
        description="Drives the app's own export dialog: opens the draft if it is "
                    "not already open, sets the parameters asked for, and waits "
                    "for the file. Every parameter given is verified against the "
                    "control it sets, and the run refuses rather than exporting "
                    "a draft other than the one named.",
    )
    export.add_argument("--draft", required=True,
                        help="Exact draft name shown on the Jianying home page.")
    export.add_argument("--title",
                        help="Export name, which becomes the filename. Left alone "
                             "if not given, so the dialog keeps its last value.")
    export.add_argument("--output-dir", type=Path,
                        help="Directory to export into. Left alone if not given.")
    export.add_argument("--output", type=Path,
                        help="Older spelling of --output-dir, also accepting a file "
                             "path. The app writes the file itself, so a file path "
                             "contributes its parent as the directory and its stem "
                             "as the title.")
    export.add_argument("--export-dir", type=Path,
                        help="Deprecated alias for --output-dir. It now sets the "
                             "dialog's destination rather than only being searched.")
    export.add_argument("--resolution", help="480P, 720P, 1080P, 2K, 4K, 8K or 原始.")
    export.add_argument("--format", help="MOV, MP4 or MXF. MXF is unavailable for some drafts.")
    export.add_argument("--framerate", help="24, 25, 29.97, 30, 50, 59.94, 60 or 120.")
    export.add_argument("--close", action="store_true",
                        help="Dismiss the success dialog once the file is written. "
                             "Never clicks 发布.")
    export.add_argument("--no-wait", action="store_true",
                        help="Stop once the confirm click is verified, without "
                             "waiting for the file to appear.")
    export.add_argument("--timeout", type=float, default=1800)

    relink = sub.add_parser("relink-media", help="Copy a replacement video/audio file into a draft.")
    relink.add_argument("--root", type=Path, default=draft_root())
    relink.add_argument("--draft", required=True)
    relink.add_argument("--material-id", required=True)
    relink.add_argument("--media", type=Path, required=True)

    append = sub.add_parser("append-video", help="Append a video segment to a draft.")
    append.add_argument("--root", type=Path, default=draft_root())
    append.add_argument("--draft", required=True)
    append.add_argument("--video", type=Path, required=True)
    append.add_argument("--track", default="overlay")
    append.add_argument("--source-start", type=float, default=0)
    append.add_argument("--source-duration", type=float)
    append.add_argument("--speed", type=float, default=1.0)
    append.add_argument("--target-start", type=float, help="Timeline start in seconds; defaults to the project end.")

    image = sub.add_parser("append-image", help="Add a still image to a video track.")
    image.add_argument("--root", type=Path, default=draft_root())
    image.add_argument("--draft", required=True)
    image.add_argument("--image", type=Path, required=True)
    image.add_argument("--track", default="overlay")
    image.add_argument("--target-start", type=float)
    image.add_argument("--duration", type=float, default=3.0)

    sticker = sub.add_parser("append-sticker", help="Add a built-in sticker resource to a sticker track.")
    sticker.add_argument("--root", type=Path, default=draft_root())
    sticker.add_argument("--draft", required=True)
    sticker.add_argument("--resource-id", required=True, help="Jianying sticker resource id.")
    sticker.add_argument("--track", default="sticker")
    sticker.add_argument("--target-start", type=float)
    sticker.add_argument("--duration", type=float, default=3.0)

    audio = sub.add_parser("append-audio", help="Append an audio segment to a draft.")
    audio.add_argument("--root", type=Path, default=draft_root())
    audio.add_argument("--draft", required=True)
    audio.add_argument("--audio", type=Path, required=True)
    audio.add_argument("--track", default="bgm")
    audio.add_argument("--target-start", type=float, default=0)
    audio.add_argument("--source-start", type=float, default=0)
    audio.add_argument("--source-duration", type=float)
    audio.add_argument("--speed", type=float, default=1.0)
    audio.add_argument("--volume", type=float, default=1.0)
    audio.add_argument("--fade-in", type=float, default=0)
    audio.add_argument("--fade-out", type=float, default=0)
    audio.add_argument("--change-pitch", action=argparse.BooleanOptionalAction, default=False,
                       help="Let pitch follow playback speed; --no-change-pitch preserves pitch.")

    voiceover = sub.add_parser("voiceover", help="Synthesise a script into a voiceover track, or into standalone audio files.")
    voiceover.add_argument("--root", type=Path, default=draft_root())
    target = voiceover.add_mutually_exclusive_group(required=True)
    target.add_argument("--draft", help="Write the narration into this Jianying draft.")
    target.add_argument("--out", type=Path,
                        help="Write standalone audio files (plus voiceover.srt and manifest.json) here "
                             "instead of a draft, so a backend that is not Jianying can use the same voices.")
    voiceover.add_argument("--script", type=Path, required=True,
                           help="One cue per line; an optional MM:SS.s prefix pins the start time.")
    voiceover.add_argument("--track", default="bgm", help="Audio track to place the narration on (--draft only).")
    voiceover.add_argument("--engine", choices=["auto", "edge", "piper"], default="auto",
                           help="auto tries edge and falls back to piper for the whole run.")
    voiceover.add_argument("--voice", default="en-US-GuyNeural", help="edge-tts voice.")
    voiceover.add_argument("--rate", default="+0%")
    voiceover.add_argument("--pitch", default="+0Hz")
    voiceover.add_argument("--piper-model", default="en_US-libritts_r-medium")
    voiceover.add_argument("--piper-speaker", type=int, default=0)
    voiceover.add_argument("--volume", type=float, default=1.0)
    voiceover.add_argument("--fade-in", type=float, default=0)
    voiceover.add_argument("--fade-out", type=float, default=0)
    voiceover.add_argument("--gap", type=float, default=0.35,
                           help="Silence inserted between untimed cues.")
    voiceover.add_argument("--subtitles", action="store_true",
                           help="Also import the narration as subtitles (--draft only).")
    voiceover.add_argument("--subtitle-track", default="subtitle")
    voiceover.add_argument("--project-root", type=Path, default=None,
                           help="Also report paths relative to this root.")

    transcribe = sub.add_parser("transcribe", help="Offline speech-to-text; optionally import the result as subtitles.")
    transcribe.add_argument("--root", type=Path, default=draft_root())
    transcribe.add_argument("--media", type=Path, required=True)
    transcribe.add_argument("--draft", help="Import the SRT into this draft.")
    transcribe.add_argument("--track", default="subtitle")
    transcribe.add_argument("--out", type=Path, help="Where to write the SRT (default: stdout).")
    transcribe.add_argument("--model", default="small")
    transcribe.add_argument("--language")
    transcribe.add_argument("--offset", type=float, default=0.0)
    transcribe.add_argument("--vad", action=argparse.BooleanOptionalAction, default=True,
                            help="Voice-activity filter; disable for quiet on-set audio.")

    separate = sub.add_parser("separate-audio", help="Extract a video clip's sound into an aligned audio track.")
    separate.add_argument("--root", type=Path, default=draft_root())
    separate.add_argument("--draft", required=True)
    separate.add_argument("--track", required=True, help="Source video track.")
    separate.add_argument("--segment", type=int, default=0)
    separate.add_argument("--audio-track", default="separated_audio")
    separate.add_argument("--mute-source", action=argparse.BooleanOptionalAction, default=True)
    separate.add_argument("--stream-index", type=int, default=0, help="Zero-based audio stream inside the source file.")

    audio_effect = sub.add_parser("audio-effect", help="Attach a catalogue audio effect.")
    audio_effect.add_argument("--root", type=Path, default=draft_root())
    audio_effect.add_argument("--draft", required=True)
    audio_effect.add_argument("--track", required=True)
    audio_effect.add_argument("--segment", type=int, default=0)
    audio_effect.add_argument("--category", choices=["scene", "tone", "speech-to-song"], default="scene")
    audio_effect.add_argument("--name", required=True)
    audio_effect.add_argument("--param", type=float, action="append")

    for command in ("edit-audio-effect", "remove-audio-effect"):
        effect_edit = sub.add_parser(command, help="Edit parameters or remove one audio effect by material ID.")
        effect_edit.add_argument("--root", type=Path, default=draft_root())
        effect_edit.add_argument("--draft", required=True)
        effect_edit.add_argument("--track", required=True)
        effect_edit.add_argument("--segment", type=int, default=0)
        effect_edit.add_argument("--material-id", required=True)
        if command == "edit-audio-effect":
            effect_edit.add_argument("--set", dest="parameter_updates", type=_audio_parameter,
                                     action="append", required=True, metavar="INDEX=VALUE",
                                     help="Change just this parameter (0 to 100); repeat for multiple parameters.")

    clear_audio = sub.add_parser("clear-audio-effects", help="Remove all audio effects from a segment.")
    clear_audio.add_argument("--root", type=Path, default=draft_root())
    clear_audio.add_argument("--draft", required=True)
    clear_audio.add_argument("--track", required=True)
    clear_audio.add_argument("--segment", type=int, default=0)

    transition = sub.add_parser("transition", help="Add a transition to a video segment in a draft.")
    transition.add_argument("--root", type=Path, default=draft_root())
    transition.add_argument("--draft", required=True)
    transition.add_argument("--track", required=True)
    transition.add_argument("--segment", type=int, default=0)
    transition.add_argument("--name", required=True, help="Transition enum name, for example 叠化 or 上移.")
    transition.add_argument("--duration", type=float)

    transition_edit = sub.add_parser("edit-transition", help="Change an existing transition's type or duration.")
    transition_edit.add_argument("--root", type=Path, default=draft_root())
    transition_edit.add_argument("--draft", required=True)
    transition_edit.add_argument("--track", required=True)
    transition_edit.add_argument("--segment", type=int, default=0)
    transition_edit.add_argument("--name", help="New transition enum name.")
    transition_edit.add_argument("--duration", type=float, help="New duration in seconds.")

    transition_remove = sub.add_parser("remove-transition", help="Remove a transition from a video segment.")
    transition_remove.add_argument("--root", type=Path, default=draft_root())
    transition_remove.add_argument("--draft", required=True)
    transition_remove.add_argument("--track", required=True)
    transition_remove.add_argument("--segment", type=int, default=0)

    clear_transitions = sub.add_parser("clear-track-transitions", help="Remove all transitions from a video track.")
    clear_transitions.add_argument("--root", type=Path, default=draft_root())
    clear_transitions.add_argument("--draft", required=True)
    clear_transitions.add_argument("--track", required=True)

    clear_animation = sub.add_parser("clear-animations", help="Remove all animations from a timeline segment.")
    clear_animation.add_argument("--root", type=Path, default=draft_root())
    clear_animation.add_argument("--draft", required=True)
    clear_animation.add_argument("--track", required=True)
    clear_animation.add_argument("--segment", type=int, default=0)

    edit = sub.add_parser("edit-segment", help="Edit timing, speed, volume, or mute one segment.")
    edit.add_argument("--root", type=Path, default=draft_root())
    edit.add_argument("--draft", required=True)
    edit.add_argument("--track", required=True)
    edit.add_argument("--segment", type=int, required=True)
    edit.add_argument("--source-start", type=float)
    edit.add_argument("--source-duration", type=float)
    edit.add_argument("--target-start", type=float)
    edit.add_argument("--speed", type=float)
    edit.add_argument("--volume", type=float)
    edit.add_argument("--mute", action=argparse.BooleanOptionalAction, default=None)
    edit.add_argument("--fade-in", type=float)
    edit.add_argument("--fade-out", type=float)
    edit.add_argument("--reverse", action=argparse.BooleanOptionalAction, default=None)
    edit.add_argument("--change-pitch", action=argparse.BooleanOptionalAction, default=None,
                      help="Let pitch follow playback speed; --no-change-pitch preserves pitch.")

    split = sub.add_parser("split-segment", help="Split one timeline segment at a local time.")
    split.add_argument("--root", type=Path, default=draft_root())
    split.add_argument("--draft", required=True)
    split.add_argument("--track", required=True)
    split.add_argument("--segment", type=int, required=True)
    split.add_argument("--at", type=float, required=True, help="Seconds from the segment start.")

    duplicate = sub.add_parser("duplicate-segment", help="Duplicate one timeline segment.")
    duplicate.add_argument("--root", type=Path, default=draft_root())
    duplicate.add_argument("--draft", required=True)
    duplicate.add_argument("--track", required=True)
    duplicate.add_argument("--segment", type=int, required=True)
    duplicate.add_argument("--target-start", type=float, help="New timeline start in seconds; default is after the source.")

    track = sub.add_parser("add-track", help="Create an empty video, audio, text, filter, or effect track.")
    track.add_argument("--root", type=Path, default=draft_root())
    track.add_argument("--draft", required=True)
    track.add_argument("--name", required=True, help="Unique track name.")
    track.add_argument("--type", choices=["video", "audio", "text", "sticker", "filter", "effect"], required=True)
    track.add_argument("--index", type=int, help="Absolute insertion index; defaults to the end.")

    move = sub.add_parser("move-track", help="Move a timeline track to a new absolute layer index.")
    move.add_argument("--root", type=Path, default=draft_root())
    move.add_argument("--draft", required=True)
    move.add_argument("--track", required=True)
    move.add_argument("--index", type=int, required=True, help="New absolute index in the tracks array.")

    rename = sub.add_parser("rename-track", help="Rename a timeline track.")
    rename.add_argument("--root", type=Path, default=draft_root())
    rename.add_argument("--draft", required=True)
    rename.add_argument("--track", required=True)
    rename.add_argument("--name", required=True, help="New unique track name.")

    shift = sub.add_parser("shift-track", help="Shift every segment on a track by seconds.")
    shift.add_argument("--root", type=Path, default=draft_root())
    shift.add_argument("--draft", required=True)
    shift.add_argument("--track", required=True)
    shift.add_argument("--delta", type=float, required=True, help="Signed seconds; positive moves later.")

    track_mute = sub.add_parser("track-mute", help="Mute or unmute an entire audio/video track.")
    track_mute.add_argument("--root", type=Path, default=draft_root())
    track_mute.add_argument("--draft", required=True)
    track_mute.add_argument("--track", required=True)
    track_mute.add_argument("--muted", action=argparse.BooleanOptionalAction, default=True)

    visibility = sub.add_parser("segment-visibility", help="Show or hide one timeline segment.")
    visibility.add_argument("--root", type=Path, default=draft_root())
    visibility.add_argument("--draft", required=True)
    visibility.add_argument("--track", required=True)
    visibility.add_argument("--segment", type=int, required=True)
    visibility.add_argument("--visible", action=argparse.BooleanOptionalAction, default=True)

    move_segment_parser = sub.add_parser("move-segment", help="Move one segment to a compatible track.")
    move_segment_parser.add_argument("--root", type=Path, default=draft_root())
    move_segment_parser.add_argument("--draft", required=True)
    move_segment_parser.add_argument("--from-track", required=True)
    move_segment_parser.add_argument("--to-track", required=True)
    move_segment_parser.add_argument("--segment", type=int, required=True)
    move_segment_parser.add_argument("--target-start", type=float)

    remove_segment = sub.add_parser("delete-segment", help="Delete one segment from a track.")
    remove_segment.add_argument("--root", type=Path, default=draft_root())
    remove_segment.add_argument("--draft", required=True)
    remove_segment.add_argument("--track", required=True)
    remove_segment.add_argument("--segment", type=int, required=True)

    remove_track = sub.add_parser("delete-track", help="Delete an entire timeline track.")
    remove_track.add_argument("--root", type=Path, default=draft_root())
    remove_track.add_argument("--draft", required=True)
    remove_track.add_argument("--track", required=True)

    resources = sub.add_parser("resources", help="Search the bundled filter/effect catalog.")
    resources.add_argument("--kind", choices=["filter", "video-effect", "face-effect", "mask", "mix-mode", "audio-scene", "audio-tone", "audio-speech-to-song", "animation-in", "animation-out", "animation-group", "text-animation-in", "text-animation-out", "text-animation-loop"], required=True)
    resources.add_argument("--query", default="")
    resources.add_argument("--limit", type=int, default=20)
    resources.add_argument("--free-only", action="store_true")

    visual_parsers = {}
    for command, help_text in (
        ("transform", "Change position, scale, rotation, opacity, and flips."),
        ("keyframe", "Set a linear keyframe or clear a property's keyframes."),
        ("filter", "Attach a catalog filter to a video segment."),
        ("video-effect", "Attach a scene or character effect to a video segment."),
        ("remove-effect", "Unlink a filter/video effect, or remove a dedicated effect-track segment."),
    ):
        item = sub.add_parser(command, help=help_text)
        item.add_argument("--root", type=Path, default=draft_root())
        item.add_argument("--draft", required=True)
        item.add_argument("--track", required=True)
        item.add_argument("--segment", type=int, default=0, help="Zero-based segment index.")
        visual_parsers[command] = item

    transform = visual_parsers["transform"]
    for flag in ("x", "y", "scale", "scale-x", "scale-y", "rotation", "opacity"):
        transform.add_argument("--" + flag, type=float)
    transform.add_argument("--flip-horizontal", action=argparse.BooleanOptionalAction, default=None)
    transform.add_argument("--flip-vertical", action=argparse.BooleanOptionalAction, default=None)

    crop = sub.add_parser("crop", help="Crop a video material with normalized edges.")
    crop.add_argument("--root", type=Path, default=draft_root())
    crop.add_argument("--draft", required=True)
    crop.add_argument("--track", required=True)
    crop.add_argument("--segment", type=int, default=0)
    crop.add_argument("--left", type=float)
    crop.add_argument("--top", type=float)
    crop.add_argument("--right", type=float)
    crop.add_argument("--bottom", type=float)

    keyframe = visual_parsers["keyframe"]
    keyframe.add_argument("--property", choices=list(KEYFRAME_PROPERTIES), required=True)
    action = keyframe.add_mutually_exclusive_group(required=True)
    action.add_argument("--time", type=float, help="Seconds from the selected segment's start.")
    action.add_argument("--clear", action="store_true")
    keyframe.add_argument("--value", type=float)

    clear_keyframe = sub.add_parser("clear-keyframes", help="Remove all keyframes from a segment.")
    clear_keyframe.add_argument("--root", type=Path, default=draft_root())
    clear_keyframe.add_argument("--draft", required=True)
    clear_keyframe.add_argument("--track", required=True)
    clear_keyframe.add_argument("--segment", type=int, default=0)

    adjust = sub.add_parser("adjust", help="Apply fixed brightness, contrast, or saturation to a video segment.")
    adjust.add_argument("--root", type=Path, default=draft_root())
    adjust.add_argument("--draft", required=True)
    adjust.add_argument("--track", required=True)
    adjust.add_argument("--segment", type=int, default=0)
    adjust.add_argument("--brightness", type=float, help="-1 to 1")
    adjust.add_argument("--contrast", type=float, help="-1 to 1")
    adjust.add_argument("--saturation", type=float, help="-1 to 1")

    filter_parser = visual_parsers["filter"]
    filter_parser.add_argument("--name", required=True)
    filter_parser.add_argument("--intensity", type=float, default=100, help="Strength from 0 to 100.")
    effect_parser = visual_parsers["video-effect"]
    effect_parser.add_argument("--kind", choices=["scene", "character"], default="scene")
    effect_parser.add_argument("--name", required=True)
    effect_parser.add_argument("--param", type=float, action="append", help="Repeat in catalog parameter order; 0-100.")
    visual_parsers["remove-effect"].add_argument("--material-id", required=True)

    clear_effects = sub.add_parser("clear-effects", help="Remove all filters/video effects from a segment.")
    clear_effects.add_argument("--root", type=Path, default=draft_root())
    clear_effects.add_argument("--draft", required=True)
    clear_effects.add_argument("--track", required=True)
    clear_effects.add_argument("--segment", type=int, default=0)

    track_effect = sub.add_parser("track-effect", help="Add a scene or character effect to a dedicated effect track.")
    track_effect.add_argument("--root", type=Path, default=draft_root())
    track_effect.add_argument("--draft", required=True)
    track_effect.add_argument("--track", required=True)
    track_effect.add_argument("--kind", choices=["scene", "character"], default="scene")
    track_effect.add_argument("--name", required=True)
    track_effect.add_argument("--start", type=float, default=0)
    track_effect.add_argument("--duration", type=float, required=True)
    track_effect.add_argument("--param", type=float, action="append", help="Repeat in catalog parameter order; 0-100.")

    track_filter = sub.add_parser("track-filter", help="Add a catalogue filter to a dedicated filter track.")
    track_filter.add_argument("--root", type=Path, default=draft_root())
    track_filter.add_argument("--draft", required=True)
    track_filter.add_argument("--track", required=True)
    track_filter.add_argument("--name", required=True)
    track_filter.add_argument("--start", type=float, default=0)
    track_filter.add_argument("--duration", type=float, required=True)
    track_filter.add_argument("--intensity", type=float, default=100)

    track_edit = sub.add_parser("edit-track-effect", help="Edit timing or parameters of a dedicated effect/filter segment.")
    track_edit.add_argument("--root", type=Path, default=draft_root())
    track_edit.add_argument("--draft", required=True)
    track_edit.add_argument("--track", required=True)
    track_edit.add_argument("--segment", type=int, default=0)
    track_edit.add_argument("--start", type=float)
    track_edit.add_argument("--duration", type=float)
    track_edit.add_argument("--intensity", type=float, help="Filter strength from 0 to 100.")
    track_edit.add_argument("--param", dest="parameter_updates", type=_audio_parameter,
                            action="append", metavar="INDEX=VALUE",
                            help="Video effect parameter as a 0-100 percentage; repeat for multiple parameters.")

    mix_mode = sub.add_parser("mix-mode", help="Set a video segment's blend mode.")
    mix_mode.add_argument("--root", type=Path, default=draft_root())
    mix_mode.add_argument("--draft", required=True)
    mix_mode.add_argument("--track", required=True)
    mix_mode.add_argument("--segment", type=int, default=0)
    mix_mode.add_argument("--name", required=True, help="Blend mode, such as 滤色 or 正片叠底.")

    animation = sub.add_parser("animation", help="Add an intro, outro, or group animation.")
    animation.add_argument("--root", type=Path, default=draft_root())
    animation.add_argument("--draft", required=True)
    animation.add_argument("--track", required=True)
    animation.add_argument("--segment", type=int, default=0)
    animation.add_argument("--kind", choices=["in", "out", "group"], required=True)
    animation.add_argument("--name", required=True)
    animation.add_argument("--duration", type=float)

    text_animation = sub.add_parser("text-animation", help="Add a text intro, outro, or loop animation to a title/subtitle.")
    text_animation.add_argument("--root", type=Path, default=draft_root())
    text_animation.add_argument("--draft", required=True)
    text_animation.add_argument("--track", required=True)
    text_animation.add_argument("--segment", type=int, default=0)
    text_animation.add_argument("--kind", choices=["in", "out", "loop"], required=True)
    text_animation.add_argument("--name", required=True)
    text_animation.add_argument("--duration", type=float, help="Intro/outro duration in seconds; loop fills the segment.")

    mask = sub.add_parser("mask", help="Add a mask to a video segment.")
    mask.add_argument("--root", type=Path, default=draft_root())
    mask.add_argument("--draft", required=True)
    mask.add_argument("--track", required=True)
    mask.add_argument("--segment", type=int, default=0)
    mask.add_argument("--name", required=True, help="Mask name, such as 圆形 or 矩形.")
    mask.add_argument("--center-x", type=float, default=0)
    mask.add_argument("--center-y", type=float, default=0)
    mask.add_argument("--size", type=float, default=0.5)
    mask.add_argument("--rotation", type=float, default=0)
    mask.add_argument("--feather", type=float, default=0)
    mask.add_argument("--invert", action="store_true")
    mask.add_argument("--rect-width", type=float)
    mask.add_argument("--round-corner", type=float)
    mask.add_argument("--expansion", type=float, default=0, help="Mask expansion, -100 to 100.")

    mask_edit = sub.add_parser("edit-mask", help="Edit geometry of an existing video mask.")
    mask_edit.add_argument("--root", type=Path, default=draft_root())
    mask_edit.add_argument("--draft", required=True)
    mask_edit.add_argument("--track", required=True)
    mask_edit.add_argument("--segment", type=int, default=0)
    mask_edit.add_argument("--center-x", type=float)
    mask_edit.add_argument("--center-y", type=float)
    mask_edit.add_argument("--size", type=float)
    mask_edit.add_argument("--rotation", type=float)
    mask_edit.add_argument("--feather", type=float)
    mask_edit.add_argument("--invert", action=argparse.BooleanOptionalAction, default=None)
    mask_edit.add_argument("--rect-width", type=float)
    mask_edit.add_argument("--round-corner", type=float)
    mask_edit.add_argument("--expansion", type=float)

    chroma = sub.add_parser("chroma", help="Add a green-screen/chroma key to a video segment.")
    chroma.add_argument("--root", type=Path, default=draft_root())
    chroma.add_argument("--draft", required=True)
    chroma.add_argument("--track", required=True)
    chroma.add_argument("--segment", type=int, default=0)
    chroma.add_argument("--color", required=True, help="Key color in #RRGGBBAA format.")
    chroma.add_argument("--intensity", type=float, default=20)
    chroma.add_argument("--shadow", type=float, default=0)
    chroma.add_argument("--edge-smooth", type=float, default=0)
    chroma.add_argument("--spill", type=float, default=0)

    background = sub.add_parser("background", help="Add blur or color background filling.")
    background.add_argument("--root", type=Path, default=draft_root())
    background.add_argument("--draft", required=True)
    background.add_argument("--track", required=True)
    background.add_argument("--segment", type=int, default=0)
    background.add_argument("--type", choices=["blur", "color"], required=True)
    background.add_argument("--blur", type=float, default=0.0625)
    background.add_argument("--color", default="#00000000")

    remove_resource_parser = sub.add_parser("remove-resource", help="Remove an animation, mask, chroma, or background.")
    remove_resource_parser.add_argument("--root", type=Path, default=draft_root())
    remove_resource_parser.add_argument("--draft", required=True)
    remove_resource_parser.add_argument("--track", required=True)
    remove_resource_parser.add_argument("--segment", type=int, default=0)
    remove_resource_parser.add_argument("--material-id", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "probe":
        codec_dir = None
        codec_error = None
        try:
            from .native_codec import resolve_jianying_version_dir
            codec_dir = str(resolve_jianying_version_dir())
        except Exception as exc:  # a probe reports absence; it does not crash on it
            codec_error = str(exc)
        result = {
            "platform": sys.platform,
            "install_root": str(install_root()),
            "installed_version": _installed_version(install_root()),
            "codec_dir": codec_dir,
            "draft_root": str(draft_root()),
            "draft_root_exists": draft_root().is_dir(),
        }
        if codec_error:
            result["codec_error"] = codec_error
        print(to_json(result) if args.as_json else "\n".join(f"{k}: {v}" for k, v in result.items()))
        return 0
    if args.command == "drafts":
        if args.check:
            return _report_draft_store(args.root, as_json=args.as_json)
        result = [asdict(item) for item in list_drafts(args.root)]
        print(to_json(result) if args.as_json else "\n".join(f"{item['name']}\t{item['path']}" for item in result))
        return 0
    if args.command == "inspect":
        print(to_json(inspect_draft(args.draft)))
        return 0
    if args.command == "doctor":
        result = diagnose_draft(args.draft)
        print(to_json(result))
        return 0 if result.get("ok") else 1
    if args.command == "media-resources":
        print(to_json(list_draft_resources(args.draft, args.kind)))
        return 0
    if args.command == "text-resources":
        result = list_text_decorations(args.root, args.query, args.limit)
        print(to_json(result) if args.as_json else "\n".join(
            f"{item.get('kind')}\t{item.get('name') or '<unnamed>'}\t{item.get('effect_id')}\t{item.get('resource_id')}"
            for item in result
        ))
        return 0
    if args.command == "bundle":
        print(to_json(bundle_draft(args.source, args.target)))
        return 0
    if args.command == "create":
        from .edit import create_video_draft

        path = create_video_draft(
            args.root,
            args.name,
            args.video,
            width=args.width,
            height=args.height,
            duration=args.duration,
        )
        print(to_json({"draft": str(path), "name": args.name}))
        return 0
    if args.command == "set-cover":
        path = set_draft_cover(args.root, args.draft, args.image)
        print(to_json({"cover": str(path), "draft": args.draft, "updated": True}))
        return 0
    if args.command == "project-settings":
        print(to_json(set_project_settings(args.root, args.draft, width=args.width, height=args.height,
                                            ratio=args.ratio, fps=args.fps)))
        return 0
    if args.command == "subtitle":
        from .edit import add_srt_subtitles

        path = add_srt_subtitles(args.root, args.draft, args.srt, track_name=args.track, offset=args.offset)
        print(to_json({"draft": str(path), "track": args.track}))
        return 0
    if args.command == "text-style":
        path = style_text_segment(
            args.root, args.draft, args.track, args.segment,
            color=args.color, size=args.size, opacity=args.opacity,
            bold=args.bold, italic=args.italic, underline=args.underline,
            x=args.x, y=args.y,
            stroke_color=args.stroke_color, stroke_width=args.stroke_width,
            stroke_opacity=args.stroke_opacity, no_stroke=args.no_stroke,
            background_color=args.background_color, background_opacity=args.background_opacity,
            background_round=args.background_round, background_height=args.background_height,
            background_width=args.background_width, background_x=args.background_x,
            background_y=args.background_y, no_background=args.no_background,
            shadow_color=args.shadow_color, shadow_opacity=args.shadow_opacity,
            shadow_diffuse=args.shadow_diffuse, shadow_distance=args.shadow_distance,
            shadow_angle=args.shadow_angle, no_shadow=args.no_shadow,
        )
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "updated": True}))
        return 0
    if args.command == "set-text":
        path = set_text_segment(args.root, args.draft, args.track, args.segment, args.text)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "updated": True}))
        return 0
    if args.command == "append-text":
        path = append_text_segment(
            args.root, args.draft, args.text, track_name=args.track,
            target_start=args.target_start, duration=args.duration, color=args.color,
            size=args.size, opacity=args.opacity, bold=args.bold, italic=args.italic,
            x=args.x, y=args.y, align={"left": 0, "center": 1, "right": 2}[args.align],
            vertical=args.vertical, stroke_color=args.stroke_color,
            stroke_width=args.stroke_width, stroke_opacity=args.stroke_opacity,
            background_color=args.background_color, background_opacity=args.background_opacity,
            background_round=args.background_round, shadow_color=args.shadow_color,
            shadow_opacity=args.shadow_opacity, shadow_diffuse=args.shadow_diffuse,
            shadow_distance=args.shadow_distance, shadow_angle=args.shadow_angle)
        print(to_json({"draft": str(path), "track": args.track, "updated": True}))
        return 0
    if args.command == "text-decoration":
        from .text import attach_text_decoration

        print(to_json(attach_text_decoration(
            args.root, args.draft, args.track, args.segment, args.kind,
            args.effect_id, args.resource_id)))
        return 0
    if args.command == "remove-text-decoration":
        from .text import remove_text_decoration

        path = remove_text_decoration(args.root, args.draft, args.track, args.segment, args.material_id)
        print(to_json({"draft": str(path), "material_id": args.material_id, "removed": True}))
        return 0
    if args.command == "edit-text-decoration":
        from .text import edit_text_decoration

        print(to_json(edit_text_decoration(
            args.root, args.draft, args.track, args.segment, args.material_id,
            kind=args.kind, effect_id=args.effect_id, resource_id=args.resource_id)))
        return 0
    if args.command == "replace-video":
        from .edit import replace_video

        path = replace_video(args.root, args.draft, args.material, args.video, material_id=args.material_id)
        print(to_json({"draft": str(path), "material": args.material, "material_id": args.material_id}))
        return 0
    if args.command == "replace-image":
        from .edit import replace_image

        path = replace_image(args.root, args.draft, args.material, args.image, material_id=args.material_id)
        print(to_json({"draft": str(path), "material": args.material, "material_id": args.material_id, "updated": True}))
        return 0
    if args.command == "freeze-frame":
        path = create_freeze_frame(args.root, args.draft, args.track, args.segment,
                                   args.at, args.duration, args.freeze_track, args.target_start)
        print(to_json({"draft": str(path), "track": args.freeze_track,
                       "at": args.at, "duration": args.duration, "updated": True}))
        return 0
    if args.command == "export":
        output_dir, title = _export_destination(args)
        try:
            result = export_draft(
                args.draft,
                output_dir=output_dir,
                title=title,
                resolution=args.resolution,
                format=args.format,
                framerate=args.framerate,
                close=args.close,
                timeout=args.timeout,
                wait=not args.no_wait,
                # Progress goes to stderr so that stdout stays the JSON document
                # even when the run is redirected to a file.
                log=lambda message: print(f"  {message}", file=sys.stderr),
            )
        except ExportFailed as exc:
            print(f"export failed: {exc}", file=sys.stderr)
            return 1
        print(to_json(result))
        return 0
    if args.command == "replace-audio":
        from .edit import replace_audio

        path = replace_audio(args.root, args.draft, args.material, args.audio, material_id=args.material_id)
        print(to_json({"draft": str(path), "material": args.material, "material_id": args.material_id, "updated": True}))
        return 0
    if args.command == "relink-media":
        from .edit import relink_media

        path = relink_media(args.root, args.draft, args.material_id, args.media)
        print(to_json({"draft": str(path), "material_id": args.material_id, "updated": True}))
        return 0
    if args.command == "append-video":
        from .edit import append_video

        path = append_video(
            args.root,
            args.draft,
            args.video,
            track_name=args.track,
            source_start=args.source_start,
            source_duration=args.source_duration,
            speed=args.speed,
            target_start=args.target_start,
        )
        print(to_json({"draft": str(path), "track": args.track, "speed": args.speed}))
        return 0
    if args.command == "append-image":
        from .edit import append_image

        path = append_image(args.root, args.draft, args.image, track_name=args.track,
                            target_start=args.target_start, duration=args.duration)
        print(to_json({"draft": str(path), "track": args.track, "duration": args.duration}))
        return 0
    if args.command == "append-sticker":
        from .edit import append_sticker

        path = append_sticker(args.root, args.draft, args.resource_id, track_name=args.track,
                              target_start=args.target_start, duration=args.duration)
        print(to_json({"draft": str(path), "track": args.track, "resource_id": args.resource_id,
                       "duration": args.duration}))
        return 0
    if args.command == "append-audio":
        from .edit import append_audio

        path = append_audio(
            args.root,
            args.draft,
            args.audio,
            track_name=args.track,
            target_start=args.target_start,
            source_start=args.source_start,
            source_duration=args.source_duration,
            speed=args.speed,
            volume=args.volume,
            fade_in=args.fade_in,
            fade_out=args.fade_out,
            change_pitch=args.change_pitch,
        )
        print(to_json({"draft": str(path), "track": args.track, "volume": args.volume}))
        return 0
    if args.command == "separate-audio":
        from .audio import separate_audio

        print(to_json(separate_audio(args.root, args.draft, args.track, args.segment,
                                    audio_track=args.audio_track, mute_source=args.mute_source,
                                    stream_index=args.stream_index)))
        return 0
    if args.command == "move-track":
        path = move_track(args.root, args.draft, args.track, args.index)
        print(to_json({"draft": str(path), "track": args.track, "index": args.index, "updated": True}))
        return 0
    if args.command == "rename-track":
        path = rename_track(args.root, args.draft, args.track, args.name)
        print(to_json({"draft": str(path), "track": args.track, "name": args.name, "updated": True}))
        return 0
    if args.command == "shift-track":
        path = shift_track(args.root, args.draft, args.track, args.delta)
        print(to_json({"draft": str(path), "track": args.track, "delta": args.delta, "updated": True}))
        return 0
    if args.command == "clear-keyframes":
        path = clear_keyframes(args.root, args.draft, args.track, args.segment)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "updated": True}))
        return 0
    if args.command == "clear-effects":
        path = clear_segment_effects(args.root, args.draft, args.track, args.segment)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "updated": True}))
        return 0
    if args.command == "track-mute":
        path = set_track_mute(args.root, args.draft, args.track, args.muted)
        print(to_json({"draft": str(path), "track": args.track, "muted": args.muted, "updated": True}))
        return 0
    if args.command == "segment-visibility":
        path = set_segment_visibility(args.root, args.draft, args.track, args.segment, args.visible)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment,
                       "visible": args.visible, "updated": True}))
        return 0

    if args.command == "move-segment":
        path = move_segment(args.root, args.draft, args.from_track, args.to_track,
                            args.segment, args.target_start)
        print(to_json({"draft": str(path), "from_track": args.from_track,
                       "to_track": args.to_track, "segment": args.segment,
                       "target_start": args.target_start, "updated": True}))
        return 0
    if args.command == "audio-effect":
        from .edit import add_audio_effect
        path = add_audio_effect(args.root, args.draft, args.track, args.segment, args.name,
                                category=args.category, params=args.param)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment,
                       "category": args.category, "effect": args.name}))
        return 0
    if args.command == "edit-audio-effect":
        updates = dict(args.parameter_updates)
        if len(updates) != len(args.parameter_updates):
            parser.error("Each audio parameter index may be specified only once")
        print(to_json(edit_audio_effect(args.root, args.draft, args.track, args.segment,
                                        args.material_id, parameters=updates)))
        return 0
    if args.command == "remove-audio-effect":
        print(to_json(remove_audio_effect(args.root, args.draft, args.track, args.segment,
                                          args.material_id)))
        return 0
    if args.command == "clear-audio-effects":
        path = clear_audio_effects(args.root, args.draft, args.track, args.segment)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "updated": True}))
        return 0
    if args.command == "transition":
        from .edit import add_transition

        path = add_transition(args.root, args.draft, args.track, args.segment, args.name, args.duration)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "transition": args.name}))
        return 0
    if args.command == "edit-transition":
        from .edit import edit_transition

        path = edit_transition(args.root, args.draft, args.track, args.segment,
                               transition_name=args.name, duration=args.duration)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "updated": True}))
        return 0
    if args.command == "remove-transition":
        from .edit import remove_transition

        path = remove_transition(args.root, args.draft, args.track, args.segment)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "updated": True}))
        return 0
    if args.command == "clear-track-transitions":
        from .edit import clear_track_transitions

        path = clear_track_transitions(args.root, args.draft, args.track)
        print(to_json({"draft": str(path), "track": args.track, "updated": True}))
        return 0
    if args.command == "clear-animations":
        path = clear_segment_animations(args.root, args.draft, args.track, args.segment)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "updated": True}))
        return 0
    if args.command == "edit-segment":
        path = edit_segment(
            args.root,
            args.draft,
            args.track,
            args.segment,
            source_start=args.source_start,
            source_duration=args.source_duration,
            target_start=args.target_start,
            speed=args.speed,
            volume=args.volume,
            mute=args.mute,
            fade_in=args.fade_in,
            fade_out=args.fade_out,
            reverse=args.reverse,
            change_pitch=args.change_pitch,
        )
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment}))
        return 0
    if args.command == "split-segment":
        path = split_segment(args.root, args.draft, args.track, args.segment, args.at)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment,
                       "split_at": args.at, "updated": True}))
        return 0
    if args.command == "duplicate-segment":
        path = duplicate_segment(args.root, args.draft, args.track, args.segment, args.target_start)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment,
                       "target_start": args.target_start, "updated": True}))
        return 0
    if args.command == "add-track":
        path = add_track(args.root, args.draft, args.name, args.type, args.index)
        print(to_json({"draft": str(path), "track": args.name, "type": args.type, "index": args.index}))
        return 0
    if args.command == "delete-segment":
        path = delete_segment(args.root, args.draft, args.track, args.segment)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "deleted": True}))
        return 0
    if args.command == "delete-track":
        path = delete_track(args.root, args.draft, args.track)
        print(to_json({"draft": str(path), "track": args.track, "deleted": True}))
        return 0
    if args.command == "resources":
        print(to_json(list_resources(args.kind, args.query, args.limit, args.free_only)))
        return 0
    if args.command == "transform":
        path = transform_segment(
            args.root, args.draft, args.track, args.segment,
            x=args.x, y=args.y, scale=args.scale, scale_x=args.scale_x, scale_y=args.scale_y,
            rotation=args.rotation, opacity=args.opacity,
            flip_horizontal=args.flip_horizontal, flip_vertical=args.flip_vertical,
        )
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment}))
        return 0
    if args.command == "crop":
        path = crop_segment(args.root, args.draft, args.track, args.segment,
                            left=args.left, top=args.top, right=args.right, bottom=args.bottom)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "updated": True}))
        return 0
    if args.command == "keyframe":
        path = set_keyframe(args.root, args.draft, args.track, args.segment, args.property,
                            time=args.time, value=args.value, clear=args.clear)
        print(to_json({"draft": str(path), "track": args.track, "property": args.property, "cleared": args.clear}))
        return 0
    if args.command == "adjust":
        path = adjust_segment(args.root, args.draft, args.track, args.segment,
                              brightness=args.brightness, contrast=args.contrast,
                              saturation=args.saturation)
        print(to_json({"draft": str(path), "track": args.track, "segment": args.segment, "updated": True}))
        return 0
    if args.command in {"filter", "video-effect"}:
        kind = "filter" if args.command == "filter" else ("video-effect" if args.kind == "scene" else "face-effect")
        print(to_json(attach_effect(args.root, args.draft, args.track, args.segment, kind, args.name,
                                   intensity=getattr(args, "intensity", 100), params=getattr(args, "param", None))))
        return 0
    if args.command == "remove-effect":
        path = remove_effect(args.root, args.draft, args.track, args.segment, args.material_id)
        print(to_json({"draft": str(path), "material_id": args.material_id, "removed": True}))
        return 0
    if args.command == "track-effect":
        print(to_json(add_track_effect(args.root, args.draft, args.track, args.kind, args.name,
                                       args.start, args.duration, params=args.param)))
        return 0
    if args.command == "track-filter":
        print(to_json(add_track_filter(args.root, args.draft, args.track, args.name,
                                       args.start, args.duration, intensity=args.intensity)))
        return 0
    if args.command == "edit-track-effect":
        updates = dict(args.parameter_updates or [])
        if len(updates) != len(args.parameter_updates or []):
            parser.error("Each effect parameter index may be specified only once")
        print(to_json(edit_track_effect(args.root, args.draft, args.track, args.segment,
                                        start=args.start, duration=args.duration,
                                        intensity=args.intensity, params=updates)))
        return 0
    if args.command == "mix-mode":
        print(to_json(attach_mix_mode(args.root, args.draft, args.track, args.segment, args.name)))
        return 0
    if args.command == "animation":
        result = attach_animation(args.root, args.draft, args.track, args.segment, args.kind, args.name, args.duration)
        print(to_json(result))
        return 0
    if args.command == "text-animation":
        result = attach_text_animation(args.root, args.draft, args.track, args.segment, args.kind, args.name, args.duration)
        print(to_json(result))
        return 0
    if args.command == "mask":
        result = add_mask(args.root, args.draft, args.track, args.segment, args.name,
                          center_x=args.center_x, center_y=args.center_y, size=args.size,
                          rotation=args.rotation, feather=args.feather, invert=args.invert,
                          rect_width=args.rect_width, round_corner=args.round_corner,
                          expansion=args.expansion)
        print(to_json(result))
        return 0
    if args.command == "edit-mask":
        result = edit_mask(args.root, args.draft, args.track, args.segment,
                           center_x=args.center_x, center_y=args.center_y, size=args.size,
                           rotation=args.rotation, feather=args.feather, invert=args.invert,
                           rect_width=args.rect_width, round_corner=args.round_corner,
                           expansion=args.expansion)
        print(to_json(result))
        return 0
    if args.command == "chroma":
        result = add_chroma(args.root, args.draft, args.track, args.segment, args.color,
                            intensity=args.intensity, shadow=args.shadow,
                            edge_smooth=args.edge_smooth, spill=args.spill)
        print(to_json(result))
        return 0
    if args.command == "background":
        result = add_background(args.root, args.draft, args.track, args.segment, args.type,
                                blur=args.blur, color=args.color)
        print(to_json(result))
        return 0
    if args.command == "remove-resource":
        path = remove_resource(args.root, args.draft, args.track, args.segment, args.material_id)
        print(to_json({"draft": str(path), "material_id": args.material_id, "removed": True}))
        return 0
    if args.command == "voiceover":
        from .tts import add_voiceover, synthesize_to_dir

        if args.out:
            draft_only = [name for name, used in (
                ("--track", args.track != "bgm"), ("--volume", args.volume != 1.0),
                ("--fade-in", args.fade_in != 0), ("--fade-out", args.fade_out != 0),
                ("--subtitles", args.subtitles)) if used]
            if draft_only:
                parser.error("--out cannot use " + ", ".join(draft_only)
                             + "; those only apply when writing into a draft")
            print(to_json(synthesize_to_dir(
                args.script, args.out, engine=args.engine, voice=args.voice,
                rate=args.rate, pitch=args.pitch, model=args.piper_model,
                speaker=args.piper_speaker, gap=args.gap,
                project_root=args.project_root)))
            return 0
        print(to_json(add_voiceover(
            args.root, args.draft, args.script, track=args.track, engine=args.engine,
            voice=args.voice, rate=args.rate, pitch=args.pitch,
            model=args.piper_model, speaker=args.piper_speaker, volume=args.volume,
            fade_in=args.fade_in, fade_out=args.fade_out, gap=args.gap,
            subtitles=args.subtitles, subtitle_track=args.subtitle_track)))
        return 0
    if args.command == "transcribe":
        from . import asr
        from .edit import add_srt_subtitles

        utterances, language = asr.transcribe(args.media, model=args.model,
                                              language=args.language, vad=args.vad)
        text = asr.to_srt(utterances, offset=args.offset)
        target = args.out
        if target is None and args.draft:
            target = Path(tempfile.mkdtemp(prefix="jianying-asr-")) / f"{args.media.stem}.srt"
        if target is not None:
            target.write_text(text, encoding="utf-8")
            if args.draft:
                add_srt_subtitles(args.root, args.draft, target, track_name=args.track)
        else:
            print(text)
        print(to_json({"media": str(args.media), "language": language,
                       "utterances": len(utterances), "srt": str(target) if target else None,
                       "draft": args.draft}), file=sys.stderr)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
