"""Set the export directory through Jianying's folder picker.

Unlike every other surface in this project, the picker is a stock Win32
``#32770`` dialog and exposes a full UI Automation tree, so it can be driven
by control rather than by pixels. Measured on this machine:

    EditControl    '文件夹:'      → the path box
    ButtonControl  '选择文件夹'    → confirm
    ButtonControl  '取消'         → cancel

The path field on the export dialog itself is read-only, so this picker is the
only way in. It is opened by the folder button to the right of that field.
"""

from __future__ import annotations

from .errors import ControlError

import ctypes
import time
from pathlib import Path

import uiautomation as auto
import win32gui

PICKER_TITLE = "请选择导出路径"
PICKER_CLASS = "#32770"
CONFIRM_LABEL = "选择文件夹"

_u32 = ctypes.windll.user32


class FolderPickerFailed(ControlError):
    """Raised when the picker cannot be found or committed."""


def find_picker(timeout: float = 8.0, poll: float = 0.3) -> int:
    found: list[int] = []

    def callback(hwnd, _):
        if not _u32.IsWindowVisible(hwnd):
            return
        if win32gui.GetClassName(hwnd) != PICKER_CLASS:
            return
        if win32gui.GetWindowText(hwnd) != PICKER_TITLE:
            return
        found.append(hwnd)

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found.clear()
        win32gui.EnumWindows(callback, None)
        if found:
            return found[0]
        time.sleep(poll)
    raise FolderPickerFailed(f"no {PICKER_TITLE!r} dialog appeared within {timeout:.0f}s")


def _controls(hwnd: int) -> tuple[auto.Control, auto.Control, auto.Control]:
    window = auto.ControlFromHandle(hwnd)
    if not window:
        raise FolderPickerFailed(f"could not attach to the picker (hwnd={hwnd})")

    edit = confirm = cancel = None
    for child in window.GetChildren():
        kind = child.ControlTypeName
        name = child.Name or ""
        if kind == "EditControl" and edit is None:
            edit = child
        elif kind == "ButtonControl" and CONFIRM_LABEL in name:
            confirm = child
        elif kind == "ButtonControl" and "取消" in name:
            cancel = child

    missing = [n for n, c in (("edit", edit), ("confirm", confirm)) if c is None]
    if missing:
        raise FolderPickerFailed(f"picker is missing expected controls: {missing}")
    return edit, confirm, cancel


def set_export_directory(dialog_hwnd: int, directory: Path, *,
                         capture, open_button_offset: tuple[int, int]) -> str:
    """Open the picker from the dialog and choose `directory`.

    `capture` returns a Capture of the export dialog; `open_button_offset` is
    the folder button in that dialog's coordinates.
    """
    target = Path(directory)
    try:
        resolved = target.resolve()
    except OSError as exc:
        raise FolderPickerFailed(f"cannot resolve {target}: {exc}") from exc
    if not resolved.is_dir():
        raise FolderPickerFailed(f"not a directory: {resolved}")

    shot = capture()
    point = shot.to_screen(*open_button_offset)
    from . import window as window_mod

    if window_mod.top_window_at(*point) != dialog_hwnd:
        raise FolderPickerFailed(
            f"the folder button at {point} is covered by another window"
        )

    from . import input as input_mod

    input_mod.click(*point, settle=2.0)
    picker = find_picker()

    edit, confirm, _ = _controls(picker)
    previous = ""
    try:
        previous = edit.GetValuePattern().Value
    except Exception:
        pass

    try:
        edit.GetValuePattern().SetValue(str(resolved))
    except Exception as exc:
        # Fall back to typing, which the control also accepts.
        edit.Click()
        time.sleep(0.4)
        auto.SendKeys("{Ctrl}a", waitTime=0.05)
        time.sleep(0.2)
        auto.SendKeys(str(resolved), waitTime=0.01)
    time.sleep(0.6)

    written = edit.GetValuePattern().Value
    if Path(written).resolve() != resolved:
        raise FolderPickerFailed(
            f"the picker holds {written!r} rather than the requested {resolved}"
        )

    confirm.Click()
    time.sleep(1.5)

    if _u32.IsWindow(picker) and _u32.IsWindowVisible(picker):
        raise FolderPickerFailed("clicked 选择文件夹 but the picker is still open")

    return f"export directory set to {resolved} (was {previous!r})"
