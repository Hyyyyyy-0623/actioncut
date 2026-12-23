"""Select an option from a Jianying dropdown.

Three measured quirks make this more than a click:

* the popup is its own window — a layered, owned, topmost ``Qt622QWindowIcon``
  roughly 280px wide — not part of the dialog, so the dialog's pixels do not
  change while it is open
* being layered, ``PrintWindow`` renders nothing for it; only a screen grab
  sees the options
* a fast synthetic click is swallowed. The popup closes as if the click had
  landed outside it and the value never changes. Holding the button down for
  ~150ms makes the selection take

Row spacing is measured off each popup rather than fixed, because it is not
fixed: see ``row_geometry``.
"""

from __future__ import annotations

from .errors import ControlError

import time
from dataclasses import dataclass, replace

import numpy as np
from PIL import ImageGrab

try:
    import win32gui
except ModuleNotFoundError:  # pure image-analysis helpers still work on macOS
    win32gui = None

from . import input as input_mod, matching, window as window_mod

POPUP_CLICK_X = 140

# The first option's title, measured at 41.5, 41.5 and 42.5 on the 格式, 帧率
# and 分辨率 popups — the same to within a pixel and a half across all three.
POPUP_FIRST_ROW_Y = 40
# Only a fallback, for a popup too short to measure. See row_geometry.
POPUP_ROW_PITCH = 45
POPUP_MIN_PITCH, POPUP_MAX_PITCH = 20.0, 70.0

# The popup window's top strip shows the dropdown field it hangs from, and the
# popup extends below its own panel into shadow. Bands outside the panel are
# the field above or the dialog showing through below, so both are cut away.
POPUP_FIELD_STRIP_Y = 25

# Sanity bounds only. These are not how the popup is identified — class and
# ownership do that. They were once tight (200x300..400x600), measured off the
# resolution dropdown at 280x441, and that silently rejected the 格式 dropdown,
# which is 280x208 because it offers three options rather than seven. Every
# 格式 selection failed with "no popup appeared" while the popup was plainly on
# screen.
POPUP_MIN_SIZE = (120, 80)
POPUP_MAX_SIZE = (800, 900)

# Option order, read off each popup.
RESOLUTION_OPTIONS = ("480P", "720P", "1080P", "2K", "4K", "8K", "原始")
# Eight, not five. 29.97, 59.94 and 120 are all really there — the earlier
# five-entry list came from a sweep whose clicks stepped over them and landed
# on 24/25/30/50/60 by coincidence, which made a wrong list look verified.
FRAMERATE_OPTIONS = ("24", "25", "29.97", "30", "50", "59.94", "60", "120")
# MXF renders grey on this draft, so it is listed but not selectable.
FORMAT_OPTIONS = ("MOV", "MP4", "MXF")

# Horizontal extents for the read-back crops, in dialog and popup coordinates.
FIELD_TEXT_LEFT, FIELD_TEXT_RIGHT = 458, 578
POPUP_TEXT_LEFT, POPUP_TEXT_RIGHT = 85, 270
READBACK_ROW_PAD = 12

# Option titles on this dialog are short — 480P, 1080P, 2K, 原始 — and measure
# 15 to 34px wide. The subtitles underneath them (854*480, 1920*1080) run past
# 50. Anything wider than this is a subtitle, not an option, and including one
# shifts every row below it by a whole row.
POPUP_TITLE_MAX_WIDTH = 45

# Only a confident disagreement is allowed to fail a selection. The same string
# drawn by the same control matches itself at 1.000, so a correct read is not
# subtle; anything less than this is treated as "could not tell" rather than as
# evidence. That matters because reading a 13x8 crop of "2K" against "8K" is
# genuinely ambiguous — they differ in one small glyph — and a read-back that
# is wrong half the time is worse than no read-back at all.
READBACK_CONFIDENT = 0.95


class DropdownFailed(ControlError):
    """Raised when a dropdown cannot be opened, found, committed or verified."""


@dataclass(frozen=True)
class Popup:
    hwnd: int
    origin: tuple[int, int]
    size: tuple[int, int]
    first_row_y: float = float(POPUP_FIRST_ROW_Y)
    row_pitch: float = float(POPUP_ROW_PITCH)

    def option_point(self, index: int) -> tuple[int, int]:
        return (self.origin[0] + POPUP_CLICK_X,
                int(round(self.origin[1] + self.first_row_y
                          + self.row_pitch * index)))


# Two knobs, both measured against the three real popups rather than guessed.
#
# The threshold is a fraction of the crop's own range, not an absolute value: a
# popup drawn while its dialog is not the foreground window comes out visibly
# dimmer, and a fixed cutoff finds nothing in that state. At 0.45 the option
# subtitles (854*480) keep crossing it and shift the first band by 3px; from
# 0.55 up, all three popups measure correctly.
#
# The merge gap exists because one line of text can break into several bands
# where the glyphs thin out. Unmerged, "480P" reported bands 9px apart and the
# row spacing came out as 9.
POPUP_INK_FRACTION = 0.60
POPUP_BAND_MERGE = 6

# How far a text band may sit from the straight line through all of them before
# the spacing is called irregular. Bands from the dialog behind the popup miss
# by tens of pixels; genuine rows miss by a handful.
POPUP_FIT_TOLERANCE = 6.0


def _ink_bands(image) -> list[tuple[int, int]]:
    """Rows of text ink, as (top, bottom), one band per line of text."""
    grey = np.asarray(image.convert("L"), dtype=np.float32)
    if grey.max() - grey.min() < 25:
        return []
    threshold = grey.min() + POPUP_INK_FRACTION * (grey.max() - grey.min())
    ink = (grey > threshold).sum(axis=1)

    raw, start = [], None
    for y, count in enumerate(ink):
        if count > 3 and start is None:
            start = y
        elif count <= 3 and start is not None:
            raw.append((start, y - 1))
            start = None
    if start is not None:
        raw.append((start, len(ink) - 1))

    merged: list[tuple[int, int]] = []
    for band in raw:
        if merged and band[0] - merged[-1][1] <= POPUP_BAND_MERGE:
            merged[-1] = (merged[-1][0], band[1])
        else:
            merged.append(band)
    return merged


def title_bands(popup_image):
    """Every option title in the popup, as (top, bottom, tight crop).

    Bands wider than POPUP_TITLE_MAX_WIDTH are dropped as subtitles, and the
    band above POPUP_FIELD_STRIP_Y is the dropdown field showing through the
    popup's top edge rather than an option.
    """
    out = []
    for top, bottom in _ink_bands(popup_image):
        if (top + bottom) / 2 <= POPUP_FIELD_STRIP_Y:
            continue
        crop = _tight(popup_image.crop(
            (POPUP_TEXT_LEFT, top - 2, POPUP_TEXT_RIGHT, bottom + 2)))
        if crop is None or crop.width > POPUP_TITLE_MAX_WIDTH:
            continue
        out.append((top, bottom, crop))
    return out


def _fit_pitch(centres: list[float]) -> float | None:
    """Least-squares row spacing, or None when the bands are not evenly spaced.

    The first two bands on their own are too noisy to measure a pitch from: on
    the 帧率 popup they read 35.5 where the rows are 32 apart, and that 3.5px
    error accumulates until the aim for 59.94 lands on the row below it. A fit
    over all eight reads 31.8.

    The fit is only trusted when every band lies close to the line. It cannot
    simply be used always: the popup window extends below its own panel, so
    bands picked up from the dialog behind would drag the slope anywhere.
    """
    n = len(centres)
    xs = np.arange(n, dtype=np.float64)
    ys = np.asarray(centres, dtype=np.float64)
    slope, intercept = np.polyfit(xs, ys, 1)
    if np.max(np.abs(intercept + slope * xs - ys)) > POPUP_FIT_TOLERANCE:
        return None
    return float(slope)


def row_geometry(popup_image) -> tuple[float, float]:
    """(first row centre, row pitch), measured from the popup's own text.

    The pitch is not a constant, and assuming it was is how this went wrong
    twice over. The 分辨率 dropdown draws a subtitle under every option
    (``854*1080``) and spaces its rows 45px apart; 格式 and 帧率 have no
    subtitles and pack theirs 32px apart. Aiming every popup with the 45 that
    was measured on 分辨率 alone walked off the end of the others: 格式's third
    row missed the panel entirely, and 帧率's 29.97, 59.94 and 120 could not be
    reached at all — while appearing to work, because 45 is close enough to 32
    that the clicks landed on five of the eight rows.
    """
    bands = title_bands(popup_image)
    if len(bands) < 2:
        raise DropdownFailed(
            f"the popup shows {len(bands)} option row(s); cannot measure spacing"
        )

    centres = [(top + bottom) / 2 for top, bottom, _ in bands]
    fitted = _fit_pitch(centres) if len(centres) >= 3 else None
    if fitted is not None:
        first = float(np.polyfit(np.arange(len(centres), dtype=np.float64),
                                 np.asarray(centres, dtype=np.float64), 1)[1])
        pitch = fitted
    else:
        first, pitch = centres[0], centres[1] - centres[0]

    if not POPUP_MIN_PITCH <= pitch <= POPUP_MAX_PITCH:
        raise DropdownFailed(
            f"the popup's rows are {pitch:.1f}px apart, outside the "
            f"{POPUP_MIN_PITCH:.0f}..{POPUP_MAX_PITCH:.0f} range this code knows "
            f"how to aim at"
        )
    # A first row far from where every measured popup puts it means the top row
    # is dim — an option unavailable for this draft renders grey — and the band
    # we found is really the second one. Everything below would then be aimed a
    # whole row out, so refuse rather than mis-click.
    if abs(first - POPUP_FIRST_ROW_Y) > pitch / 2:
        raise DropdownFailed(
            f"the popup's first row is at y={first:.0f}, not near "
            f"{POPUP_FIRST_ROW_Y}; the top row may be missing"
        )
    return first, pitch


def find_popup(dialog_hwnd: int) -> Popup | None:
    """Locate the dropdown popup owned by this dialog.

    Identified by ownership rather than by title: its title is the generic
    'JianyingPro', which half the app's helper windows also carry.
    """
    if win32gui is None:
        raise DropdownFailed("Jianying desktop dropdown control is only available on Windows")
    found: list[Popup] = []

    def callback(hwnd, _):
        if not window_mod._u32.IsWindowVisible(hwnd):
            return
        if win32gui.GetClassName(hwnd) != "Qt622QWindowIcon":
            return
        if window_mod._u32.GetWindow(hwnd, 4) != dialog_hwnd:      # GW_OWNER
            return
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width, height = right - left, bottom - top
        if not (POPUP_MIN_SIZE[0] < width < POPUP_MAX_SIZE[0]
                and POPUP_MIN_SIZE[1] < height < POPUP_MAX_SIZE[1]):
            return
        found.append(Popup(hwnd, (left, top), (width, height)))

    win32gui.EnumWindows(callback, None)
    return found[0] if found else None


def grab_popup(popup: Popup):
    """Photograph a popup. PrintWindow renders nothing for a layered window."""
    x, y = popup.origin
    width, height = popup.size
    return ImageGrab.grab(bbox=(x, y, x + width, y + height))


# Where the dropdown field sits horizontally, in dialog coordinates. The label
# is found by matching; its row tells us the y, and the field is always to the
# right of it.
FIELD_CENTRE_X = 540
LABEL_MIN_SCORE = 0.90


def locate_by_label(dialog_image, label_spec, *, field_x: int = FIELD_CENTRE_X):
    """Find a dropdown row from its label text.

    Rows cannot be addressed by a fixed offset. Measured on this dialog: with
    分辨率 set to 原始 a hint line appears beneath it and 格式 lands at y=396;
    with any other resolution the hint is gone and 格式 moves to y=304. The
    labels themselves stay put relative to their own row, so the label is what
    gets matched.
    """
    from . import locate as locate_mod

    match = locate_mod.find_in_image(dialog_image, label_spec, min_score=LABEL_MIN_SCORE)
    return int(field_x), int(match.center_y), match.score


def _tight(image):
    """The ink bounding box of a crop, or None when it holds no text."""
    grey = np.asarray(image.convert("L"), dtype=np.float32)
    if grey.max() - grey.min() < 25:
        return None
    threshold = grey.min() + 0.45 * (grey.max() - grey.min())
    ys, xs = np.where(grey > threshold)
    if not len(ys):
        return None
    return image.crop((int(xs.min()), int(ys.min()),
                       int(xs.max()) + 1, int(ys.max()) + 1))


def read_value(dialog_image, popup_image, row_y: float,
               count: int) -> tuple[int | None, float]:
    """(row the field appears to show, how sure) — (None, 0.0) when unsure.

    Reads the field by matching its glyphs against each option's title in the
    popup. Both are the same string drawn by the same control, so the right row
    is a pixel-for-pixel match.

    Crops are anchored on the text bands the popup actually shows, not on the
    row positions extrapolated from the first two. The extrapolation drifts by
    a couple of pixels per row — harmless for a 45px-tall click target, but
    enough to clip a glyph out of a 13x8 read-back crop and hand the win to the
    next row along. Anchoring on the bands fixed both cases measured: 2K read
    back at 1.000 and 8K at 1.000, where extrapolated crops had reported 2K for
    a field that said 8K.
    """
    field = _tight(dialog_image.crop(
        (FIELD_TEXT_LEFT, int(row_y) - READBACK_ROW_PAD,
         FIELD_TEXT_RIGHT, int(row_y) + READBACK_ROW_PAD)))
    if field is None:
        return None, 0.0

    titles = [crop for _top, _bottom, crop in title_bands(popup_image)][:count]
    if len(titles) != count:
        return None, 0.0

    best, best_score = None, -1.0
    for index, title in enumerate(titles):
        try:
            score = matching.find_scaled(title, field).score
        except ValueError:
            # The glyphs cannot fit inside this row's crop at any scale, which
            # is itself an answer: this is not the row that is showing.
            score = 0.0
        if score > best_score:
            best, best_score = index, score
    return best, max(best_score, 0.0)


# Points in the dialog's empty left column, below the cover preview. They are
# used only to fold a popup away, and only after each is confirmed to sit
# outside the popup and to belong to the dialog.
DISMISS_OFFSETS = ((250, 600), (250, 400), (250, 300))


def _dismiss_popup(dialog_hwnd: int, popup: Popup, *, capture) -> bool:
    """Fold a popup away without committing an option.

    Escape does not work here: the Qt popup ignores both a posted WM_KEYDOWN
    and a real key event. Clicking outside it does work. The click only happens
    once the point is confirmed to be outside the popup's rectangle *and* to
    belong to the dialog, so it cannot land on an option — or on whatever
    window happens to be behind the dialog.
    """
    shot = capture()
    left, top = popup.origin
    right, bottom = left + popup.size[0], top + popup.size[1]
    for offset in DISMISS_OFFSETS:
        point = shot.to_screen(*offset)
        if left <= point[0] <= right and top <= point[1] <= bottom:
            continue
        if window_mod.top_window_at(*point) != dialog_hwnd:
            continue
        input_mod.click(*point, settle=0.8)
        return True
    return False


def open_popup(dialog_hwnd: int, dropdown_offset: tuple[int, int],
               *, capture, timeout: float = 6.0) -> Popup:
    """Click a dropdown control and wait for its popup to appear, then measure it.

    The popup fades in, so the first grab can catch a half-drawn frame. That is
    retried rather than trusted. If the measurement never succeeds the popup is
    folded away before raising: leaving it open covers the control it hangs
    from, and every later attempt then fails with "covered by another window"
    — which points at the wrong thing entirely.
    """
    shot = capture()
    point = shot.to_screen(*dropdown_offset)
    if window_mod.top_window_at(*point) != dialog_hwnd:
        raise DropdownFailed(
            f"the dropdown at {point} is covered by another window; refusing to click"
        )
    input_mod.click(*point, settle=1.2)

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        popup = find_popup(dialog_hwnd)
        if popup is not None:
            last: DropdownFailed | None = None
            for _ in range(4):
                time.sleep(0.35)
                try:
                    first, pitch = row_geometry(grab_popup(popup))
                except DropdownFailed as exc:
                    last = exc
                    continue
                return replace(popup, first_row_y=first, row_pitch=pitch)
            if not _dismiss_popup(dialog_hwnd, popup, capture=capture):
                raise DropdownFailed(
                    f"could not measure the popup ({last}) and could not fold it "
                    f"away either; close it by hand before retrying"
                )
            raise DropdownFailed(f"could not measure the popup: {last}")
        time.sleep(0.3)
    raise DropdownFailed(f"no dropdown popup appeared for dialog {dialog_hwnd}")


def select(dialog_hwnd: int, dropdown_offset: tuple[int, int], index: int,
           *, capture, label: str = "", options: tuple[str, ...] | None = None) -> str:
    """Open a dropdown, choose the option at `index`, and check that it took.

    What is checked is the click, not the pixels. The press has to fall inside
    the popup's row span, and the popup has to be gone afterwards — an option
    that is unavailable for this draft ignores the click and leaves the popup
    sitting there. Both of those are reliable.

    Reading the field back is attempted as well, and a confident disagreement
    fails the call. It is deliberately not the primary gate: a 13x8 crop of
    "2K" against "8K" differs in one small glyph, and a check that is wrong
    half the time would reject selections that were fine.

    Returns a line describing what was picked and what was observed.
    """
    popup = open_popup(dialog_hwnd, dropdown_offset, capture=capture)
    popup_image = grab_popup(popup)
    count = len(options) if options else index + 1
    name = options[index] if options and index < len(options) else str(index)
    point = popup.option_point(index)

    # Where the popup's rows actually are, from the first row down to the last
    # one this list implies. An index past the end would otherwise be clicked
    # into the empty space below the panel, which selects nothing.
    half = popup.row_pitch / 2
    row_top = popup.origin[1] + popup.first_row_y - half
    row_bottom = popup.origin[1] + popup.first_row_y + popup.row_pitch * (count - 1) + half
    if not row_top <= point[1] <= row_bottom:
        raise DropdownFailed(
            f"row {index} of {count} would be clicked at y={point[1]}, outside the "
            f"popup's rows ({row_top:.0f}..{row_bottom:.0f}); refusing to click"
        )

    row_y = int(dropdown_offset[1])

    def field_crop(image):
        return _tight(image.crop((FIELD_TEXT_LEFT, row_y - READBACK_ROW_PAD,
                                  FIELD_TEXT_RIGHT, row_y + READBACK_ROW_PAD)))

    before = field_crop(capture().image)

    # press_click, not click: a fast synthetic click is swallowed here and the
    # popup just closes.
    input_mod.press_click(*point, hold=0.15, settle=1.8)

    still_open = find_popup(dialog_hwnd)
    if still_open is not None:
        # Fold it away first: left open it covers the control it hangs from,
        # and every later attempt then fails with "covered by another window",
        # which points at the wrong cause entirely.
        _dismiss_popup(dialog_hwnd, still_open, capture=capture)
        raise DropdownFailed(
            f"the dropdown popup is still open after clicking row {index} "
            f"({name!r}); the row did not accept the click — it may be "
            f"unavailable for this draft"
        )

    shot = capture()
    after = field_crop(shot.image)
    seen, confidence = read_value(shot.image, popup_image, row_y, count)

    if seen is not None and confidence >= READBACK_CONFIDENT and seen != index:
        other = options[seen] if options and seen < len(options) else str(seen)
        raise DropdownFailed(
            f"asked for {name!r} (row {index}) but the field reads {other!r} "
            f"(row {seen}, match {confidence:.3f})"
        )

    if seen == index:
        how = f"field reads back as {name} (match {confidence:.3f})"
    elif before is not None and after is not None and before.tobytes() != after.tobytes():
        how = "field changed"
    else:
        how = "field unchanged, so the value was already this one"

    return f"selected {label or 'option'} = {name} (index {index}; {how})"
