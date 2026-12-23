"""Drive Jianying Pro's macOS export dialog through Accessibility APIs."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from AppKit import (
    NSApplicationActivateIgnoringOtherApps,
    NSPasteboard,
    NSPasteboardItem,
    NSPasteboardTypeString,
    NSRunningApplication,
)
import ApplicationServices as AX
from Quartz import (
    CGEventCreateKeyboardEvent,
    CGEventCreateMouseEvent,
    CGEventPost,
    CGEventSetFlags,
    CGEventSourceCreate,
    CGWarpMouseCursorPosition,
    kCGEventFlagMaskCommand,
    kCGEventLeftMouseDown,
    kCGEventLeftMouseUp,
    kCGHIDEventTap,
    kCGMouseButtonLeft,
    kCGEventSourceStateHIDSystemState,
)

from ..paths import install_root
from . import verify
from .errors import ControlError


BUNDLE_ID = "com.lemon.lvpro"
MAIN_TITLE = "剪映专业版"
EXPORT_TITLE = "导出"

# macOS virtual key codes. Text itself is inserted as Unicode; these are only
# used for shortcuts and navigation keys.
KEY_A = 0
KEY_V = 9
KEY_E = 14
KEY_TAB = 48

FIELD_DESCRIPTIONS = {
    "resolution": "ExportSharpnessInput",
    "format": "ExportFormatInput",
    "framerate": "FrameRateInput",
}


class ExportFailed(ControlError):
    """Raised when a macOS export step cannot be verified."""


def _noop(_message: str) -> None:
    pass


def _normalise_option(value: str) -> str:
    return value.strip().casefold().replace("fps", "").replace(" ", "")


def _path_matches_draft(path: Path, draft_name: str) -> bool:
    return path.stem == draft_name


def _attribute(element, name):
    error, value = AX.AXUIElementCopyAttributeValue(element, name, None)
    return value if error == AX.kAXErrorSuccess else None


def _children(element) -> list:
    value = _attribute(element, AX.kAXChildrenAttribute)
    return list(value) if value else []


def _walk(element) -> Iterator:
    yield element
    for child in _children(element):
        yield from _walk(child)


def _text(element, attribute: str) -> str:
    value = _attribute(element, attribute)
    return value if isinstance(value, str) else ""


def _description(element) -> str:
    return _text(element, AX.kAXDescriptionAttribute)


def _title(element) -> str:
    return _text(element, AX.kAXTitleAttribute)


def _value(element) -> str:
    return _text(element, AX.kAXValueAttribute)


def _geometry(element) -> tuple[float, float, float, float]:
    position = _attribute(element, AX.kAXPositionAttribute)
    size = _attribute(element, AX.kAXSizeAttribute)
    if position is None or size is None:
        raise ExportFailed("an Accessibility element has no usable position or size")
    ok_position, point = AX.AXValueGetValue(position, AX.kAXValueCGPointType, None)
    ok_size, dimensions = AX.AXValueGetValue(size, AX.kAXValueCGSizeType, None)
    if not ok_position or not ok_size:
        raise ExportFailed("could not read an Accessibility element's geometry")
    return point.x, point.y, dimensions.width, dimensions.height


def _centre(element) -> tuple[float, float]:
    x, y, width, height = _geometry(element)
    return x + width / 2, y + height / 2


def _mouse_click(element, *, count: int = 1) -> None:
    point = _centre(element)
    source = CGEventSourceCreate(kCGEventSourceStateHIDSystemState)
    CGWarpMouseCursorPosition(point)
    time.sleep(0.25)
    for _ in range(count):
        down = CGEventCreateMouseEvent(
            source, kCGEventLeftMouseDown, point, kCGMouseButtonLeft
        )
        up = CGEventCreateMouseEvent(
            source, kCGEventLeftMouseUp, point, kCGMouseButtonLeft
        )
        CGEventPost(kCGHIDEventTap, down)
        time.sleep(0.2)
        CGEventPost(kCGHIDEventTap, up)
        time.sleep(0.12)


def _press_key(keycode: int, *, flags: int = 0) -> None:
    for down in (True, False):
        event = CGEventCreateKeyboardEvent(None, keycode, down)
        if flags:
            CGEventSetFlags(event, flags)
        CGEventPost(kCGHIDEventTap, event)
        time.sleep(0.04)


def _press_default_action() -> None:
    """Invoke the frontmost Jianying dialog's default action reliably."""
    try:
        completed = subprocess.run(
            [
                "/usr/bin/osascript",
                "-e",
                'tell application "System Events"',
                "-e",
                f'tell first application process whose bundle identifier is "{BUNDLE_ID}"',
                "-e",
                "set frontmost to true",
                "-e",
                "delay 0.3",
                "-e",
                "key code 36",
                "-e",
                "end tell",
                "-e",
                "end tell",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except subprocess.TimeoutExpired as exc:
        raise ExportFailed("timed out while confirming the Jianying export") from exc
    if completed.returncode:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise ExportFailed(f"could not invoke Jianying's default action: {detail}")


def _paste_text(text: str) -> None:
    """Paste Unicode text while restoring every previous clipboard item."""
    pasteboard = NSPasteboard.generalPasteboard()
    snapshots: list[dict[str, bytes]] = []
    for item in pasteboard.pasteboardItems() or []:
        stored: dict[str, bytes] = {}
        for data_type in item.types() or []:
            data = item.dataForType_(data_type)
            if data is not None:
                stored[str(data_type)] = bytes(data)
        snapshots.append(stored)
    pasteboard.clearContents()
    pasteboard.setString_forType_(text, NSPasteboardTypeString)
    _press_key(KEY_V, flags=kCGEventFlagMaskCommand)
    time.sleep(0.15)
    pasteboard.clearContents()
    restored = []
    for snapshot in snapshots:
        item = NSPasteboardItem.alloc().init()
        for data_type, data in snapshot.items():
            item.setData_forType_(data, data_type)
        restored.append(item)
    if restored:
        pasteboard.writeObjects_(restored)


class _MacController:
    def __init__(self, *, timeout: float = 25.0):
        if not AX.AXIsProcessTrusted():
            raise ExportFailed(
                "macOS Accessibility permission is required; enable Codex or "
                "Terminal under System Settings > Privacy & Security > Accessibility"
            )
        self.timeout = timeout
        self.running = self._running_application()
        self.running.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        time.sleep(0.35)
        self.application = AX.AXUIElementCreateApplication(
            self.running.processIdentifier()
        )

    def activate(self) -> None:
        self.running.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        time.sleep(0.25)

    def _running_application(self):
        apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE_ID)
        if apps:
            return apps[0]
        from AppKit import NSWorkspace

        app_path = install_root()
        if not app_path.is_dir():
            raise ExportFailed(f"Jianying application not found: {app_path}")
        launched = NSWorkspace.sharedWorkspace().launchApplication_(str(app_path))
        if not launched:
            raise ExportFailed(f"could not launch Jianying: {app_path}")
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE_ID)
            if apps:
                return apps[0]
            time.sleep(0.2)
        raise ExportFailed("Jianying did not launch within the timeout")

    def windows(self) -> list:
        value = _attribute(self.application, AX.kAXWindowsAttribute)
        return list(value) if value else []

    def focused_window(self):
        return _attribute(self.application, AX.kAXFocusedWindowAttribute)

    def wait_for_window(self, title: str, *, timeout: float | None = None):
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while time.monotonic() < deadline:
            focused = self.focused_window()
            if focused is not None and title in {_title(focused), _description(focused)}:
                return focused
            for window in self.windows():
                for candidate in _walk(window):
                    if (
                        _text(candidate, AX.kAXRoleAttribute)
                        in {AX.kAXWindowRole, AX.kAXSheetRole}
                        and title in {_title(candidate), _description(candidate)}
                    ):
                        return candidate
            time.sleep(0.15)
        shown = sorted(
            {
                _title(window) or _description(window)
                for window in self.windows()
            }
        )
        raise ExportFailed(f"window {title!r} did not appear; visible titles: {shown}")

    def find_all(self, root, *, description: str) -> list:
        return [element for element in _walk(root) if _description(element) == description]

    def find(self, root, *, description: str):
        matches = self.find_all(root, description=description)
        if not matches:
            raise ExportFailed(f"Accessibility element {description!r} was not found")
        # Duplicate QML accessibility nodes share the same rectangle. Choosing
        # the uppermost one also avoids FrameRateInput in the subtitle panel.
        return min(matches, key=lambda item: _geometry(item)[1])

    def cancel_button(self, window):
        button = _attribute(window, AX.kAXCancelButtonAttribute)
        if button is not None:
            return button
        buttons = self._bottom_buttons(window)
        if len(buttons) < 2:
            raise ExportFailed(f"window {_title(window)!r} has no cancel button")
        return sorted(buttons, key=lambda item: _geometry(item)[0])[-2]

    def _bottom_buttons(self, window) -> list:
        buttons = [
            element
            for element in _walk(window)
            if _text(element, AX.kAXRoleAttribute) == AX.kAXButtonRole
        ]
        if not buttons:
            return []
        bottom = max(_geometry(element)[1] for element in buttons)
        return [
            element for element in buttons
            if abs(_geometry(element)[1] - bottom) < 4
        ]

    def open_draft_from_home(self, window, draft_name: str) -> None:
        marker = f"HomePageDraftTitle:{draft_name}"
        matches = [
            element
            for element in _walk(window)
            if marker in (_description(element) + " " + _value(element))
        ]
        if not matches:
            raise ExportFailed(
                f"draft {draft_name!r} is not visible on Jianying's home page"
            )
        largest = max(
            matches, key=lambda item: _geometry(item)[2] * _geometry(item)[3]
        )
        _mouse_click(largest, count=2)
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            editor = self.wait_for_window(MAIN_TITLE, timeout=1.0)
            if self.find_all(editor, description="MainWindowTitleBarExportBtn"):
                return
            time.sleep(0.2)
        raise ExportFailed(f"draft {draft_name!r} did not open in the editor")

    def open_export_dialog(self, draft_name: str):
        focused = self.focused_window()
        if focused is not None and _title(focused) == EXPORT_TITLE:
            return focused
        main = self.wait_for_window(MAIN_TITLE)
        if not self.find_all(main, description="MainWindowTitleBarExportBtn"):
            self.open_draft_from_home(main, draft_name)
        self.running.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        _press_key(KEY_E, flags=kCGEventFlagMaskCommand)
        dialog = self.wait_for_window(EXPORT_TITLE)
        time.sleep(0.45)
        return dialog

    def output_path(self, dialog) -> Path:
        candidates: list[Path] = []
        for element in _walk(dialog):
            for raw in (_description(element), _value(element)):
                if not raw or not raw.startswith("/"):
                    continue
                path = Path(raw)
                if path.suffix.lower() in verify.MEDIA_SUFFIXES:
                    candidates.append(path)
        if not candidates:
            raise ExportFailed("the export dialog did not expose its output path")
        return max(candidates, key=lambda path: len(str(path)))

    def select_option(self, dialog, field: str, wanted: str) -> Any:
        description = FIELD_DESCRIPTIONS[field]
        control = self.find(dialog, description=description)
        self.activate()
        _mouse_click(control)

        deadline = time.monotonic() + 4.0
        popup = None
        options: list[tuple[str, Any]] = []
        while time.monotonic() < deadline:
            popup = self.focused_window()
            if popup is not None and _title(popup) == "":
                options = [
                    (_description(element) or _value(element), element)
                    for element in _walk(popup)
                    if _text(element, AX.kAXRoleAttribute) == AX.kAXStaticTextRole
                    and (_description(element) or _value(element))
                ]
                if options:
                    break
            time.sleep(0.1)
        wanted_key = _normalise_option(wanted)
        match = next(
            (element for label, element in options if _normalise_option(label) == wanted_key),
            None,
        )
        if match is None:
            available = ", ".join(label for label, _ in options) or "(none)"
            raise ExportFailed(
                f"{field} value {wanted!r} is unavailable; popup offers: {available}"
            )
        self.activate()
        _mouse_click(match)
        return self.wait_for_window(EXPORT_TITLE, timeout=4.0)

    def set_title(self, dialog, title: str):
        if not title.strip() or "/" in title or "\0" in title:
            raise ValueError("export title must be non-empty and cannot contain '/' or NUL")
        field = self.find(dialog, description="ExportFileNameInput")
        self.activate()
        _mouse_click(field)
        _press_key(KEY_A, flags=kCGEventFlagMaskCommand)
        _paste_text(title)
        _press_key(KEY_TAB)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            dialog = self.wait_for_window(EXPORT_TITLE, timeout=1.0)
            if self.output_path(dialog).stem == title:
                return dialog
            time.sleep(0.1)
        raise ExportFailed("the export title did not update after typing")

    def start_export(self, rendered_path: Path, *, attempts: int = 3) -> int:
        """Start rendering and verify that Jianying accepted the action."""
        for attempt in range(1, attempts + 1):
            _press_default_action()
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                if rendered_path.exists():
                    return attempt
                focused = self.focused_window()
                if focused is not None and not self.find_all(
                    focused, description="ExportOkBtn"
                ):
                    return attempt
                time.sleep(0.15)
        raise ExportFailed(
            "Jianying kept the export dialog open after three confirmation attempts"
        )


def export_draft(
    draft_name: str,
    *,
    output_dir: Path | None = None,
    title: str | None = None,
    resolution: str | None = None,
    format: str | None = None,
    framerate: str | None = None,
    close: bool = False,
    timeout: float = 1800.0,
    wait: bool = True,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Export one draft with Jianying Pro 5.5's native macOS UI."""
    if not draft_name or not draft_name.strip():
        raise ValueError("draft name cannot be empty")
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    log = log or _noop
    result: dict[str, Any] = {
        "draft": draft_name,
        "resolution": resolution,
        "format": format,
        "framerate": framerate,
        "title": title,
        "output": None,
        "exported": False,
        "steps": [],
    }

    def note(message: str) -> None:
        result["steps"].append(message)
        log(message)

    controller = _MacController()
    dialog = controller.open_export_dialog(draft_name)
    initial_path = controller.output_path(dialog)
    note(f"export dialog opened for {initial_path.name}")
    if not _path_matches_draft(initial_path, draft_name):
        _mouse_click(controller.cancel_button(dialog))
        raise ExportFailed(
            f"the open editor appears to be {initial_path.stem!r}, not "
            f"{draft_name!r}; refusing to export the wrong draft"
        )

    for field, value in (
        ("resolution", resolution),
        ("format", format),
        ("framerate", framerate),
    ):
        if value:
            dialog = controller.select_option(dialog, field, value)
            note(f"{field} set to {value}")
    if title:
        dialog = controller.set_title(dialog, title)
        note(f"export title set to {title!r}")
    requested_dir = Path(output_dir).expanduser().resolve() if output_dir else None
    if requested_dir is not None and not requested_dir.is_dir():
        raise FileNotFoundError(f"export directory not found: {requested_dir}")
    if requested_dir is not None and not wait:
        raise ExportFailed("--output-dir on macOS requires waiting for the finished file")

    rendered_path = controller.output_path(dialog)
    final_path = requested_dir / rendered_path.name if requested_dir else rendered_path
    if rendered_path.exists():
        raise ExportFailed(
            f"output already exists and Jianying would ask to overwrite it: {rendered_path}"
        )
    if final_path != rendered_path and final_path.exists():
        raise ExportFailed(f"requested output already exists: {final_path}")
    dirs = verify.export_dirs(rendered_path.parent)
    before_outputs = verify.snapshot_outputs(dirs)
    controller.activate()
    # Jianying 5.5 exposes ExportOkBtn through Accessibility, but its QML
    # layer discards synthetic button presses. System Events delivers Return
    # as the dialog's native default action after making Jianying frontmost.
    # The first event can be swallowed while QML commits the title, so verify
    # the state transition and retry a bounded number of times.
    confirmation_attempts = controller.start_export(rendered_path)
    if confirmation_attempts > 1:
        note(f"export confirmation accepted on attempt {confirmation_attempts}")
    note(f"started export; Jianying is rendering to {rendered_path}")

    if not wait:
        result["exported"] = True
        return result

    def report(elapsed: float) -> None:
        log(f"  still rendering, {elapsed:.0f}s elapsed")

    produced = verify.wait_for_output(
        before_outputs,
        dirs,
        since=time.time(),
        timeout=timeout,
        progress=report,
    )
    if produced is None:
        raise ExportFailed(f"no new media file appeared within {timeout:.0f}s")
    if not verify.wait_until_stable(produced, timeout=min(timeout, 900)):
        raise ExportFailed(f"the file never stopped growing: {produced}")
    if produced.resolve() != rendered_path.resolve():
        raise ExportFailed(
            f"Jianying produced an unexpected file {produced}; expected {rendered_path}"
        )
    if final_path != produced:
        final_path.parent.mkdir(parents=True, exist_ok=True)
        produced = Path(shutil.move(str(produced), str(final_path)))
        note(f"moved finished export to {produced}")
    result.update(
        output=str(produced),
        size_bytes=produced.stat().st_size,
        exported=True,
    )
    note(f"exported {produced} ({produced.stat().st_size / 1e6:.2f} MB)")
    if close:
        success = controller.wait_for_window(EXPORT_TITLE, timeout=10.0)
        close_button = controller.find(success, description="ExportSucceedCloseBtn")
        controller.activate()
        _mouse_click(close_button)
        controller.wait_for_window(MAIN_TITLE, timeout=5.0)
        note("closed the export-success dialog")
    return result
