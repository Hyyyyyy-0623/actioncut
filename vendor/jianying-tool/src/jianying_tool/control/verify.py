"""Prove that an action did what it claimed.

Two checks, both adapted from the existing jianying-tool export bridge, which
had them right:

* opening a draft writes to that draft's own directory, so a before/after
  snapshot of file mtimes is how we confirm *which* draft actually opened.
  Directory mtimes are useless here — the app rewrites them for every draft
  when it starts.
* an export is only believed once a media file appears that was not there
  before and has stopped growing.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

MEDIA_SUFFIXES = (".mp4", ".mov")
MIN_OUTPUT_BYTES = 4096

# Jianying renders into a UUID-named scratch file in the output directory and
# renames it to the real name when it finishes. Measured on a live export:
#
#   22:46:50  e72b15c9-bab7-4253-a54c-b82eab589fb1.mp4   0.52 MB, still growing
#   22:46:53  旅拍卡点模板_连蜜.mp4                        22.98 MB, rename done
#
# Treating the scratch file as the product is what broke output detection: it
# was returned as "the new file", then renamed away, so the stability check
# polled a path that no longer existed and reported failure on a good export.
# A stale 0-byte UUID file had been sitting in the output directory all along,
# left by an earlier crashed export.
_RENDER_SCRATCH = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"\.(mp4|mov)$",
    re.IGNORECASE,
)


def is_render_scratch(path: Path) -> bool:
    """True for Jianying's intermediate render file rather than a real output."""
    return bool(_RENDER_SCRATCH.match(path.name))


def _walk(root: Path, max_depth: int):
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        path, depth = stack.pop()
        try:
            entries = list(path.iterdir())
        except OSError:
            continue
        for entry in entries:
            yield entry
            if depth + 1 < max_depth and entry.is_dir():
                stack.append((entry, depth + 1))


def snapshot_drafts(root: Path, max_depth: int = 2) -> dict[str, int]:
    """Modification times for every file under every draft directory."""
    state: dict[str, int] = {}
    if not root.is_dir():
        return state
    for draft in root.iterdir():
        if not draft.is_dir():
            continue
        for entry in _walk(draft, max_depth):
            try:
                state[str(entry)] = entry.stat().st_mtime_ns
            except OSError:
                continue
    return state


def changed_drafts(before: dict[str, int], after: dict[str, int], root: Path) -> list[str]:
    """Draft directory names whose files differ between two snapshots."""
    names: set[str] = set()
    for path, stamp in after.items():
        if before.get(path) == stamp:
            continue
        try:
            names.add(Path(path).relative_to(root).parts[0])
        except (ValueError, IndexError):
            continue
    return sorted(names)


@dataclass(frozen=True)
class OpenedDraft:
    expected: str
    changed: list[str]

    @property
    def ok(self) -> bool:
        return self.changed == [self.expected]


def confirm_draft_opened(before: dict[str, int], after: dict[str, int],
                         root: Path, expected: str) -> OpenedDraft:
    """Check the draft that opened is the draft that was asked for.

    More than one draft changing, or the wrong one changing, both mean the
    click did not do what we thought, so this is reported rather than smoothed
    over.
    """
    return OpenedDraft(expected=expected, changed=changed_drafts(before, after, root))


def export_dirs(extra: Path | None = None) -> list[Path]:
    """Directories an export may land in, including their subdirectories.

    Jianying writes to ``Videos/屏幕录制`` by default, and that nesting is the
    whole point of this helper: snapshotting only ``Videos`` itself found
    nothing, so a finished 30 MB export went unnoticed for the full timeout
    while the tool reported "still rendering".
    """
    dirs: list[Path] = []
    if extra is not None:
        dirs.append(extra)
    home = Path.home()
    for name in ("Videos", "Desktop", "Downloads", "Movies"):
        base = home / name
        if not base.is_dir():
            continue
        dirs.append(base)
        try:
            dirs.extend(sorted((c for c in base.iterdir() if c.is_dir()),
                               key=lambda p: p.name))
        except OSError:
            continue

    seen: set[Path] = set()
    unique: list[Path] = []
    for item in dirs:
        try:
            resolved = item.resolve()
        except OSError:
            continue
        if resolved not in seen and resolved.is_dir():
            seen.add(resolved)
            unique.append(resolved)
    return unique


def snapshot_outputs(dirs: list[Path]) -> dict[str, tuple[float, int]]:
    state: dict[str, tuple[float, int]] = {}
    for directory in dirs:
        try:
            entries = list(directory.glob("*"))
        except OSError:
            continue
        for entry in entries:
            if entry.suffix.lower() not in MEDIA_SUFFIXES:
                continue
            if is_render_scratch(entry):
                # Still being written; it will be renamed to the real name.
                continue
            try:
                info = entry.stat()
            except OSError:
                continue
            state[str(entry)] = (info.st_mtime, info.st_size)
    return state


def new_output(before: dict[str, tuple[float, int]],
               after: dict[str, tuple[float, int]],
               *, since: float | None = None,
               min_bytes: int = MIN_OUTPUT_BYTES) -> Path | None:
    """The newest media file that is new or changed relative to the baseline.

    "New" is decided by the baseline diff alone: a path absent from `before`,
    or whose (mtime, size) differs. An earlier version also required
    ``mtime >= since`` where `since` was the moment of the confirm click, and
    that rejected good exports. Measured:

        since (click)   23:00:52.979
        file mtime      23:00:50.759     -> 1 second *before* the click

    The output file's mtime is not reliably later than the action that caused
    it, so it cannot be used as the criterion. `since` is kept for callers that
    want to pass it but is deliberately not part of the decision.
    """
    best: tuple[float, Path] | None = None
    for path, (mtime, size) in after.items():
        if before.get(path) == (mtime, size):
            continue
        if size < min_bytes:
            continue
        if best is None or mtime > best[0]:
            best = (mtime, Path(path))
    return best[1] if best else None


def wait_for_output(before: dict[str, tuple[float, int]],
                    dirs: list[Path],
                    *, since: float,
                    timeout: float = 1800,
                    poll: float = 0.25,
                    progress=None,
                    progress_every: float = 5.0) -> Path | None:
    """Wait for a fresh media file to appear.

    Polls fast so detection is not the thing that makes a render feel slow,
    and reports progress: a render can take minutes, and a tool that sits
    silent for that long reads as hung rather than busy.
    """
    deadline = time.monotonic() + timeout
    started = time.monotonic()
    next_report = started + progress_every
    while time.monotonic() < deadline:
        produced = new_output(before, snapshot_outputs(dirs), since=since)
        if produced is not None:
            return produced
        now = time.monotonic()
        if progress is not None and now >= next_report:
            progress(now - started)
            next_report = now + progress_every
        time.sleep(poll)
    return None


def wait_until_stable(path: Path, *, timeout: float = 180,
                      settle: float = 1.5, poll: float = 0.5) -> bool:
    """Wait until the file has stopped growing, i.e. writing finished."""
    deadline = time.monotonic() + timeout
    previous: int | None = None
    stable_since: float | None = None
    while time.monotonic() < deadline:
        try:
            size = path.stat().st_size
        except OSError:
            return False
        now = time.monotonic()
        if size == previous:
            if stable_since is None:
                stable_since = now
            elif now - stable_since >= settle:
                return True
        else:
            previous = size
            stable_since = None
        time.sleep(poll)
    return False
