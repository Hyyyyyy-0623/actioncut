"""Synthetic mouse and keyboard input, with verification.

Two behaviours of the live app drive this module:

* a click on a window that is not active may only activate it, so the first
  click can be a no-op even when the coordinates are right — measured as a
  pixel-identical screen either side of the click
* therefore a click is never assumed to have worked; callers pass a way to
  tell, or accept the retry-once behaviour
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass

import numpy as np
from PIL import Image

try:
    import uiautomation as auto
except ModuleNotFoundError:  # image-difference helpers remain portable
    auto = None

_u32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None

DEFAULT_SETTLE = 0.35
ACTIVATE_SETTLE = 1.2

_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004

# Keyboard. Modifiers and named keys only — no character is ever injected one
# at a time. Text goes onto the clipboard and is pasted, for the reason set out
# in replace_text.
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_VK_CONTROL = 0x11
_VK_A = 0x41
_VK_V = 0x56


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _INPUT(ctypes.Structure):
    class _Value(ctypes.Union):
        # Sized to the real INPUT, which is 40 bytes on 64-bit: a DWORD type, a
        # DWORD of padding, then a 32-byte union whose largest member is
        # MOUSEINPUT. Only the keyboard member is used here, but SendInput
        # validates cbSize and returns without sending anything if it is wrong,
        # so the padding has to be carried whether or not it is read.
        _fields_ = [("ki", _KEYBDINPUT), ("padding", ctypes.c_ubyte * 32)]

    _fields_ = [("type", wintypes.DWORD), ("value", _Value)]


if _u32 is not None:
    _u32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]


def _send_key(*, vk: int = 0, scan: int = 0, flags: int = 0) -> None:
    if _u32 is None:
        raise RuntimeError("synthetic desktop input is only available on Windows")
    event = _INPUT(type=_INPUT_KEYBOARD)
    event.value.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags,
                                 time=0, dwExtraInfo=None)
    _u32.SendInput(1, ctypes.byref(event), ctypes.sizeof(_INPUT))


@dataclass(frozen=True)
class ClickOutcome:
    screen_point: tuple[int, int]
    attempts: int
    changed: bool
    note: str


def move_to(x: int, y: int) -> None:
    if auto is None:
        raise RuntimeError("synthetic desktop input is only available on Windows")
    auto.SetCursorPos(int(x), int(y))


def _click_now(x: int, y: int) -> None:
    if auto is None:
        raise RuntimeError("synthetic desktop input is only available on Windows")
    auto.Click(int(x), int(y))


def click(x: int, y: int, *, settle: float = DEFAULT_SETTLE) -> None:
    """Click a screen point, refusing if it is not reachable.

    A window can be wider than the screen — 1936 wide at x=480 puts its right
    edge past a 1920 display. PrintWindow still captures the whole window, so
    an element inside that off-screen strip locates perfectly and then the
    click does nothing. Without this check the caller sees "the screen did not
    change", which reads like a stalled app rather than an impossible target.
    """
    from . import window as window_mod

    if not window_mod.is_on_screen(x, y):
        left, top, width, height = window_mod.virtual_screen()
        raise ValueError(
            f"click target ({x},{y}) is outside the desktop "
            f"({left},{top} {width}x{height}) — the window extends past the "
            f"screen, so this point cannot be clicked"
        )
    move_to(x, y)
    time.sleep(0.05)
    _click_now(x, y)
    time.sleep(settle)


def screen_difference(before: Image.Image, after: Image.Image) -> float:
    """Mean absolute luminance difference, 0 when the two frames are equal.

    A change in size is itself a change — the export dialog shrinks from
    640x720 to 640x415 when an export starts, which is the strongest possible
    signal that the click landed. Treating that as an error instead of an
    outcome would abort the flow at exactly the moment it succeeded.
    """
    if before.size != after.size:
        return float("inf")

    a = np.asarray(before.convert("L"), dtype=np.int16)
    b = np.asarray(after.convert("L"), dtype=np.int16)
    return float(np.abs(a - b).mean())


def click_and_confirm(
    x: int,
    y: int,
    *,
    capture,
    before: Image.Image | None = None,
    settle: float = ACTIVATE_SETTLE,
    change_threshold: float = 1.0,
    retry_once: bool = True,
) -> tuple[ClickOutcome, Image.Image]:
    """Click, then check the screen actually changed.

    `capture` is a zero-argument callable returning the current image; passing
    it in keeps this module free of window-handle handling.

    A first click that changes nothing is retried once, because on an inactive
    window the first click commonly only activates it. If the retry also
    changes nothing, the outcome says so rather than reporting success.
    """
    if before is None:
        before = capture()

    click(x, y, settle=settle)
    after = capture()
    changed = screen_difference(before, after) >= change_threshold

    if changed or not retry_once:
        note = "screen changed" if changed else "screen unchanged"
        return ClickOutcome((x, y), 1, changed, note), after

    # The first click may only have activated the window; try once more.
    click(x, y, settle=settle)
    after = capture()
    changed = screen_difference(before, after) >= change_threshold
    note = ("screen changed on retry (first click only activated the window)"
            if changed else "screen unchanged after retry — click had no effect")
    return ClickOutcome((x, y), 2, changed, note), after


def press_click(x: int, y: int, *, hold: float = 0.15, settle: float = 1.5) -> None:
    """Click with a real press-and-hold.

    Jianying's dropdown popups ignore a fast synthetic click. The popup is a
    layered, owned, topmost window and a click that lands and lifts within a
    few milliseconds is swallowed: the popup closes as though the click had
    landed outside it, and the value never changes. Holding the button down
    for ~150ms makes the selection register.
    """
    if _u32 is None:
        raise RuntimeError("synthetic desktop input is only available on Windows")
    _u32.SetCursorPos(int(x), int(y))
    time.sleep(0.35)
    _u32.mouse_event(_MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(hold)
    _u32.mouse_event(_MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(settle)


def _clipboard_text(text: str | None) -> str | None:
    """Read the clipboard's text, or replace it. Returns the previous text.

    Text only. A clipboard holding an image or files is left on those formats
    rather than cleared, so restoring afterwards cannot destroy something that
    was not ours to begin with.
    """
    import win32clipboard
    import win32con

    for attempt in range(5):
        try:
            win32clipboard.OpenClipboard()
            break
        except Exception:                                           # noqa: BLE001
            # Another process is holding it; the window is short.
            time.sleep(0.2)
    else:
        raise RuntimeError("could not open the clipboard; another process holds it")

    try:
        previous = None
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            previous = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
        if text is not None:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()
    return previous


def replace_text(text: str, *, settle: float = 0.5) -> None:
    """Replace a field's contents by pasting, not by typing.

    Typing through the app's text fields is not reliable. Measured in the
    export dialog's title field, repeatedly and at 20ms, 80ms and 200ms per
    character so it is not a matter of speed: every '-' is delivered twice and
    the character after it is lost. "AB-7-CD-9" arrives as "AB----D--",
    "screen1280-720p30" as "screen1280--20p30", and the file that came out of a
    real export was named "control--ort--20p30.mp4" instead of
    "control-port-720p30.mp4". The foreground keyboard layout here is Chinese
    (HKL 0x0804), where '-' pages through input-method candidates, and the
    characters are being typed one at a time through it.

    A paste is one event carrying the text, so it does not travel through that
    path at all. The clipboard is borrowed and put back.
    """
    previous = _clipboard_text(text)
    try:
        for vk in (_VK_CONTROL, _VK_A):
            _send_key(vk=vk)
        for vk in (_VK_A, _VK_CONTROL):
            _send_key(vk=vk, flags=_KEYEVENTF_KEYUP)
        time.sleep(settle)
        for vk in (_VK_CONTROL, _VK_V):
            _send_key(vk=vk)
        for vk in (_VK_V, _VK_CONTROL):
            _send_key(vk=vk, flags=_KEYEVENTF_KEYUP)
        time.sleep(settle)
    finally:
        if previous is not None:
            _clipboard_text(previous)
