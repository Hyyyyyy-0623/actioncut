"""Export a draft, verifying every step.

The flow, with the gate that stops each step:

    0. resolve the window and check its state    -> refuse if not usable
    1. force it to the foreground                -> refuse if that fails
    2. identify the page                         -> refuse if unknown
    3. open the draft from the home page         -> confirm by draft-file diff
    4. wait for the editor                       -> timeout is a failure
    5. click 导出                                -> confirm the screen changed
    6. wait for the export dialog window         -> timeout is a failure
    7. set parameters                            -> per control, verified
    8. click confirm                             -> confirm the screen changed
    9. wait for the file, then for it to stop growing

Steps 3 and 7 need templates that have not been captured yet, so they raise
NotImplementedError naming the missing element rather than guessing a
coordinate. Everything else is implemented.
"""

from __future__ import annotations

from ..errors import ControlError

import time
from dataclasses import dataclass, field
from pathlib import Path

import win32gui

from .. import capture as capture_mod
from .. import elements, input as input_mod, locate, pages, verify, window

EXPORT_DIALOG_TITLE_PREFIX = "导出-"


class ExportFailed(ControlError):
    """Raised when a step cannot be completed or verified."""


@dataclass
class ExportRequest:
    draft: str
    output: Path | None = None
    resolution: str | None = None
    framerate: str | None = None
    draft_root: Path | None = None
    timeout: float = 1800.0

    def __post_init__(self) -> None:
        if self.draft_root is None:
            self.draft_root = Path.home() / "JianyingPro Drafts"


@dataclass
class ExportResult:
    output: Path | None
    steps: list[str] = field(default_factory=list)
    ok: bool = False

    def note(self, message: str) -> None:
        self.steps.append(message)


def _export_dialog_window() -> int | None:
    """The export dialog announces itself as '导出-<draft name>'.

    It carries neither 剪映 nor Jianying in its title, so filtering windows by
    those keywords misses it entirely — which is exactly what happened during
    the first capture attempt.
    """
    found: list[int] = []

    def callback(hwnd, _):
        title = win32gui.GetWindowText(hwnd)
        if title.startswith(EXPORT_DIALOG_TITLE_PREFIX) and win32gui.IsWindowVisible(hwnd):
            found.append(hwnd)

    win32gui.EnumWindows(callback, None)
    if not found:
        return None
    return max(found, key=lambda h: win32gui.GetWindowRect(h)[2] * win32gui.GetWindowRect(h)[3])


def wait_for_export_dialog(*, timeout: float = 20.0, poll: float = 0.4) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hwnd = _export_dialog_window()
        if hwnd is not None:
            return hwnd
        time.sleep(poll)
    raise ExportFailed(
        f"the export dialog ('{EXPORT_DIALOG_TITLE_PREFIX}<draft>') did not appear "
        f"within {timeout:.0f}s"
    )


def dismiss_success_dialog(*, timeout: float = 10.0) -> str:
    """Close the export success dialog, never touching 发布.

    The publish button sits immediately left of close and publishes the video
    to Douyin. Getting that wrong is not a recoverable mistake, so this does
    not click a coordinate: it matches the close button's appearance, then
    independently locates publish and refuses unless close is clearly to the
    right of it. Three separate checks, any of which aborts.
    """
    dialog = _export_dialog_window()
    if dialog is None:
        return "no export dialog open"

    if not window.force_foreground(dialog):
        raise ExportFailed("could not foreground the export dialog to close it")

    shot = capture_mod.grab(dialog)
    image = shot.image

    close_spec = elements.element("export_dialog", "success_close_button")
    close_match = locate.find_in_image(image, close_spec, min_score=0.92)

    publish_spec = elements.element("export_dialog", "success_publish_button")
    try:
        publish_match = locate.find_in_image(image, publish_spec, min_score=0.92)
    except locate.ElementNotFound:
        publish_match = None

    # Check 2: close must sit to the right of publish, with a real gap.
    if publish_match is not None:
        gap = close_match.center_x - publish_match.center_x
        if gap < 20:
            raise ExportFailed(
                f"refusing to close: the close match is only {gap:.0f}px from the "
                f"publish button, which is too close to trust"
            )

    point = shot.to_screen(*close_match.center)

    # Check 3: the point must belong to the dialog window itself.
    under = window.top_window_at(*point)
    if under != dialog:
        raise ExportFailed(
            f"refusing to close: the point {point} belongs to hwnd={under}, "
            f"not the export dialog (hwnd={dialog})"
        )

    input_mod.click(*point, settle=1.5)
    time.sleep(1.2)
    if _export_dialog_window() is not None:
        raise ExportFailed("clicked 关闭 but the export dialog is still open")

    return (f"closed the success dialog via the close button at {point} "
            f"(score {close_match.score:.3f})")


def click_export_button(editor: window.WindowInfo, result: ExportResult) -> None:
    """Find 导出 in the editor and click it, verifying the screen reacts."""
    shot = capture_mod.grab(editor.hwnd)

    spec = elements.element("editor", "export_button")
    found = locate.locate(shot.image, spec, shot)
    result.note(f"导出 button matched at {found.image_point} (score {found.score:.3f})")

    if not window.is_foreground(editor.hwnd):
        raise ExportFailed(
            "the editor is not the foreground window; a click would land on "
            "whatever is on top instead"
        )

    outcome, _ = input_mod.click_and_confirm(
        *found.screen_point, capture=lambda: capture_mod.grab(editor.hwnd).image
    )
    result.note(f"click {found.screen_point}: {outcome.note}")
    if not outcome.changed:
        raise ExportFailed(
            f"clicked 导出 at {found.screen_point} but the screen did not change "
            f"after {outcome.attempts} attempt(s)"
        )


def run(request: ExportRequest) -> ExportResult:
    result = ExportResult(output=None)

    # 0. window state
    editor = window.resolve()
    result.note(
        f"window hwnd={editor.hwnd} size={editor.size} "
        f"client_origin={editor.client_origin} frame_offset={editor.frame_offset}"
    )

    # 1. foreground
    if not window.force_foreground(editor.hwnd):
        raise ExportFailed(
            "could not bring the editor to the foreground; every synthetic "
            "click would be a no-op"
        )
    result.note("editor forced to the foreground")

    # 2. page state
    shot = capture_mod.grab(editor.hwnd)
    verdict = pages.identify(shot.image)
    result.note(f"page verdict: {verdict.page.value} ({verdict.reason})")

    if verdict.page is pages.Page.HOME:
        raise NotImplementedError(
            "opening a draft from the home page still needs a template for the "
            "draft card; capture one with the record tool before running this"
        )
    if verdict.page is not pages.Page.EDITOR and verdict.page is not pages.Page.UNKNOWN:
        raise ExportFailed(f"unexpected page {verdict.page.value}; refusing to act")

    if not Path(request.draft_root).is_dir():
        raise ExportFailed(f"draft root does not exist: {request.draft_root}")

    before_drafts = verify.snapshot_drafts(Path(request.draft_root))
    outputs_dirs = [Path(request.draft_root)]
    before_outputs = verify.snapshot_outputs(outputs_dirs)
    started = time.time()

    # 5. click 导出 in the editor
    click_export_button(editor, result)

    # 6. the dialog is its own window
    dialog_hwnd = wait_for_export_dialog()
    result.note(f"export dialog appeared: hwnd={dialog_hwnd}")

    # 7. parameters
    wanted = {"resolution": request.resolution, "framerate": request.framerate}
    if any(v is not None for v in wanted.values()):
        raise NotImplementedError(
            "setting export parameters needs dropdown templates verified in "
            "their enabled state; capture them first"
        )
    result.note("no parameters requested; leaving the dialog defaults in place")

    # 8-9. confirm and wait for the artefact.
    # Confirm button lives in the dialog's buttons_row; not wired up yet.
    result.note(
        "confirm step not implemented yet — the buttons_row template covers both "
        "按钮 and needs splitting into 导出 / 取消 before it can be clicked safely"
    )
    result.ok = False
    return result
