"""Open a named draft from the home page.

Cover matching is not used, and that is a deliberate choice. Two pairs of
drafts on this machine have byte-identical cover images, card thumbnails are
scaled and cropped versions of the cover so scores land around 0.7, and drafts
past the visible row cannot be reached at all. Measured on the live app:

    9月11日 / jy演示                  identical cover (same MD5)
    旅拍卡点模板_连蜜 / 旅拍模板_效果预览   identical cover
    8月19日, 9月11日, jy演示           all matched the same wrong card at 0.68

The search box filters by name instead, which sidesteps all of it: typing a
distinguishing substring left exactly one card, and clicking it opened the
right draft.
"""

from __future__ import annotations

from ..errors import ControlError

import time
from dataclasses import dataclass, field

import numpy as np

from .. import capture as capture_mod
from .. import input as input_mod, pages, window

# Measured on the home window at its 1168x780 size. These are coordinates, not
# templates: the magnifier sits in a header row whose surrounding icons shift,
# and the search field only exists while open, so there is nothing stable to
# match against until it appears.
MAGNIFIER = (929, 530)
SEARCH_FIELD = (810, 528)
FIRST_CARD = (294, 597)

# The header band holds the placeholder text while the field is open, and only
# the icon while it is closed. Measured: 10.8 closed, 19.3 open.
HEADER_BAND = (640, 500, 940, 550)
HEADER_INK_OPEN = 15.0


class OpenDraftFailed(ControlError):
    """Raised when a step cannot be completed or verified."""


@dataclass
class OpenResult:
    draft: str
    steps: list[str] = field(default_factory=list)
    opened: bool = False

    def note(self, message: str) -> None:
        self.steps.append(message)


def _header_ink(image) -> float:
    band = np.asarray(image.crop(HEADER_BAND).convert("L"), dtype=np.float32)
    return float(band.std())


def search_box_is_open(image) -> bool:
    return _header_ink(image) > HEADER_INK_OPEN


def _click_verified(shot, hwnd: int, offset, label: str, result: OpenDraftResult,
                    settle: float = 1.0) -> None:
    """Click a window-relative point, but only if the point really is that window.

    Without this check a click goes to whatever happens to be on top. That is
    not hypothetical: Jianying's own layered overlay window sits above the
    editor and swallowed every click until it was dismissed.
    """
    point = shot.to_screen(*offset)
    under = window.top_window_at(*point)
    if under != hwnd:
        raise OpenDraftFailed(
            f"{label}: the point {point} belongs to hwnd={under}, not the window "
            f"we captured (hwnd={hwnd}) — refusing to click"
        )
    input_mod.click(*point, settle=settle)
    result.note(f"clicked {label} at {point}")


def open_draft(name: str, *, timeout: float = 30.0) -> OpenResult:
    result = OpenResult(draft=name)

    home = window.resolve()
    result.note(f"home window hwnd={home.hwnd} size={home.size}")
    # Best effort. Whether a click lands depends on the window being on top at
    # the clicked point, which _click_verified checks; the foreground flag is
    # about keyboard focus and can be held by a 1x1 invisible window.
    if not window.force_foreground(home.hwnd):
        result.note("could not take the foreground; relying on the window being "
                    "on top at each click point")

    shot = capture_mod.grab(home.hwnd)
    verdict = pages.confirm(shot.image, pages.Page.HOME)
    if not verdict.confident:
        raise OpenDraftFailed(f"not on the home page: {verdict.reason}")
    result.note("confirmed on the home page")

    if not search_box_is_open(shot.image):
        _click_verified(shot, home.hwnd, MAGNIFIER, "search icon", result, settle=1.2)
        time.sleep(1.2)
        shot = capture_mod.grab(home.hwnd)
        if not search_box_is_open(shot.image):
            raise OpenDraftFailed("the search field did not open")
    result.note("search field is open")

    _click_verified(shot, home.hwnd, SEARCH_FIELD, "search field", result, settle=0.5)
    time.sleep(0.3)
    # replace_text, never appending: the field keeps its previous contents, and
    # a second run was searching for "连蜜连蜜连蜜" and finding nothing.
    input_mod.replace_text(name)
    time.sleep(2.0)
    result.note(f"searched for {name!r}")

    shot = capture_mod.grab(home.hwnd)
    _click_verified(shot, home.hwnd, FIRST_CARD, "first result card", result, settle=2.5)

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(1.0)
        try:
            editor = window.resolve()
        except LookupError:
            continue
        if editor.hwnd == home.hwnd:
            continue
        page_shot = capture_mod.grab(editor.hwnd)
        verdict = pages.confirm(page_shot.image, pages.Page.EDITOR)
        if verdict.confident:
            result.opened = True
            result.note(f"editor opened: hwnd={editor.hwnd} size={editor.size}")
            return result
        result.note(f"window changed but page is not the editor: {verdict.reason}")

    raise OpenDraftFailed(
        f"clicked the result card but no editor appeared within {timeout:.0f}s"
    )
