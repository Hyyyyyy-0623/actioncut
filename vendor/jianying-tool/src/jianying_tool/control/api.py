"""Export a draft end to end, as one call.

Find the window, open the draft, drive the export dialog's parameters, confirm,
and wait for the file. This is the orchestration the standalone jianying-control
kept inside its CLI; it lives here instead so the command line, the MCP server
and any script get the same behaviour rather than three approximations of it.

Jianying 11.x is a Qt/QML application whose window exposes no UI Automation
tree at all, so everything below works from screenshots and synthetic input.
That is why every step states a precondition and verifies a postcondition: with
no control tree to read, an unchecked action is indistinguishable from one that
silently did nothing.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import capture as capture_mod
from . import dropdown, elements, folder_picker, input as input_mod, locate, pages, verify, window
from .actions import export as export_action
from .actions import open_draft as open_draft_action
from .errors import ControlError

# The public name for every way this package can refuse. Each step keeps its
# own subclass so a traceback says where it stopped; they all inherit from
# this one so a caller needs a single except clause.
ExportFailed = ControlError

# Horizontal positions on the export dialog's parameter view. The y of each
# control comes from matching its label, because rows move: choosing any
# resolution but 原始 removes a hint line and shifts everything below it up by
# about 90px. Only x is fixed, since a control always sits right of its label.
TITLE_FIELD_X = 540           # 标题 — editable, and becomes the output filename
FOLDER_BUTTON_X = 610         # the folder button beside 导出至, which is read-only
FIELD_MIN_LABEL_SCORE = 0.90

# How long to give the app to open the export dialog after clicking 导出.
DIALOG_TIMEOUT = 25.0


def _noop(_message: str) -> None:
    pass


def _option_index(options: tuple[str, ...], value: str) -> int:
    wanted = value.strip().upper()
    for index, name in enumerate(options):
        if name.upper() == wanted:
            return index
    raise ExportFailed(
        f"unsupported value {value!r}; choose one of: {', '.join(options)}"
    )


def _require_on_top(hwnd: int, point: tuple[int, int], label: str) -> None:
    """Refuse to click a point that belongs to some other window.

    This, not the foreground check, is what decides whether a click lands. A
    window can hold the foreground while being 1x1 and invisible, and a window
    that is not the foreground can still be the top window at its own
    coordinates — both were measured here.
    """
    under = window.top_window_at(*point)
    if under != hwnd:
        raise ExportFailed(
            f"{label} at {point} is covered by hwnd={under}, not the target "
            f"hwnd={hwnd}; refusing to click"
        )


def _row_offset(dialog_image, label_name: str, x: int) -> tuple[int, int]:
    """A control's offset, with y taken from its own label."""
    spec = elements.element("export_dialog", label_name)
    _x, y, score = dropdown.locate_by_label(dialog_image, spec, field_x=x)
    if score < FIELD_MIN_LABEL_SCORE:
        raise locate.ElementNotFound(
            f"{label_name} matched at only {score:.3f}; refusing to aim at a guess"
        )
    return x, y


def _dropdown_row(dialog_image, label_name: str) -> tuple[tuple[int, int], float]:
    spec = elements.element("export_dialog", label_name)
    x, y, score = dropdown.locate_by_label(dialog_image, spec)
    return (x, y), score


def _set_title(dialog: int, title: str, capture, log) -> None:
    """Type a new export title, which becomes the output filename."""
    shot = capture()
    offset = _row_offset(shot.image, "label_title", TITLE_FIELD_X)
    point = shot.to_screen(*offset)
    if window.top_window_at(*point) != dialog:
        raise ExportFailed(f"the title field at {point} is covered; not typing")
    input_mod.click(*point, settle=0.8)
    time.sleep(0.4)
    # replace_text: the field arrives holding the draft name.
    input_mod.replace_text(title)
    time.sleep(1.0)
    log(f"export title set to {title!r} (row located at {offset})")


def _set_parameters(dialog: int, *, resolution, format, framerate, log) -> None:
    """Set the export dialog's three dropdowns, each read back afterwards.

    A dropdown click that gets swallowed still closes the popup, so "the popup
    closed" is not evidence that the value changed — and an export that quietly
    runs at the previous resolution is worse than one that refuses to start.
    """
    dialog_capture = lambda: capture_mod.grab(dialog)               # noqa: E731
    wanted = (
        (resolution, "分辨率", "label_resolution", dropdown.RESOLUTION_OPTIONS),
        (format, "格式", "label_format", dropdown.FORMAT_OPTIONS),
        (framerate, "帧率", "label_framerate", dropdown.FRAMERATE_OPTIONS),
    )
    for value, name, element_name, options in wanted:
        if not value:
            continue
        index = _option_index(options, value)
        offset, score = _dropdown_row(dialog_capture().image, element_name)
        log(f"{name} row located at {offset} (label score {score:.3f})")
        log(dropdown.select(dialog, offset, index, capture=dialog_capture,
                            label=name, options=options))


def _open_the_draft(draft_name: str, result: dict, log) -> None:
    """Get from the home page into the named draft's editor."""
    outcome = open_draft_action.open_draft(draft_name)
    for step in outcome.steps:
        log(f"  {step}")
    if not outcome.opened:
        raise ExportFailed(f"clicked the draft but no editor appeared: {draft_name}")
    result["opened_from_home"] = True


def _dialog_names_the_draft(dialog: int, draft_name: str) -> str | None:
    """The draft the open export dialog belongs to, or None if it is another.

    The dialog's title is '导出-<draft name>'. That is the only place the open
    draft's name is readable — the main window's title is always 剪映专业版 —
    so it is what stops a run from exporting whatever happened to be open when
    the caller asked for a different draft.
    """
    import win32gui

    title = win32gui.GetWindowText(dialog)
    prefix = export_action.EXPORT_DIALOG_TITLE_PREFIX
    if not title.startswith(prefix):
        return None
    shown = title[len(prefix):]
    return shown if shown == draft_name else None


def export_draft(draft_name: str, *,
                 output_dir: Path | None = None,
                 title: str | None = None,
                 resolution: str | None = None,
                 format: str | None = None,
                 framerate: str | None = None,
                 close: bool = False,
                 timeout: float = 1800.0,
                 wait: bool = True,
                 log: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Export `draft_name`, setting whichever parameters are given.

    Opens the draft if Jianying is sitting on the home page; if it is already
    in an editor, the export dialog's title is checked against the requested
    draft before anything is clicked, so asking for a draft that is not open
    fails instead of exporting the wrong one.

    `output_dir` and `title` are left alone when omitted, so the dialog keeps
    whatever the user last chose. `resolution`, `format` and `framerate` are
    likewise optional, and each one that is given is verified against the field
    it sets.
    """
    log = log or _noop
    if sys.platform != "win32":
        raise ExportFailed("Jianying desktop export is only available on Windows")
    if not draft_name or not draft_name.strip():
        raise ValueError("draft name cannot be empty")
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    # Validate the values before touching the app: a typo in --resolution
    # should not leave an export dialog open on screen.
    for value, options in ((resolution, dropdown.RESOLUTION_OPTIONS),
                           (format, dropdown.FORMAT_OPTIONS),
                           (framerate, dropdown.FRAMERATE_OPTIONS)):
        if value:
            _option_index(options, value)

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

    try:
        editor = window.resolve()
    except LookupError as exc:
        raise ExportFailed(f"no usable Jianying window: {exc}") from exc

    if export_action._export_dialog_window() is not None:
        raise ExportFailed(
            "an export dialog is already open; close it before running an export"
        )

    # Best effort only. Keyboard focus and mouse reachability are different
    # things: measured here, a 1x1 invisible window held the foreground while
    # Jianying sat at the top of the Z order and received clicks perfectly
    # well. Refusing on "is it foreground" blocked a flow that worked.
    if not window.force_foreground(editor.hwnd):
        note("could not take the foreground; relying on the window being on top "
             "at each click point")

    shot = capture_mod.grab(editor.hwnd)
    verdict = pages.identify(shot.image)
    note(f"page: {verdict.page.value} ({verdict.reason})")

    if verdict.page is pages.Page.HOME:
        _open_the_draft(draft_name, result, log)
        editor = window.resolve()
        shot = capture_mod.grab(editor.hwnd)
        verdict = pages.confirm(shot.image, pages.Page.EDITOR)
        if not verdict.confident:
            raise ExportFailed(f"the editor did not open: {verdict.reason}")
    elif verdict.page is not pages.Page.EDITOR:
        raise ExportFailed(
            f"expected the home page or the editor, found {verdict.page.value} "
            f"({verdict.reason})"
        )

    found = locate.locate(shot.image, elements.element("editor", "export_button"), shot)
    note(f"导出 button at {found.screen_point} (score {found.score:.3f})")
    _require_on_top(editor.hwnd, found.screen_point, "导出 button")

    outcome, _ = input_mod.click_and_confirm(
        *found.screen_point, capture=lambda: capture_mod.grab(editor.hwnd).image
    )
    note(f"clicked 导出: {outcome.note}")
    if not outcome.changed:
        raise ExportFailed("clicking 导出 changed nothing on screen")

    try:
        dialog = export_action.wait_for_export_dialog(timeout=DIALOG_TIMEOUT)
    except export_action.ExportFailed as exc:
        raise ExportFailed(str(exc)) from exc
    note(f"export dialog opened: hwnd={dialog}")

    shown = _dialog_names_the_draft(dialog, draft_name)
    if shown is None:
        raise ExportFailed(
            f"the export dialog belongs to a different draft; it is not "
            f"{draft_name!r}. Close it and run this with the draft open, or from "
            f"the home page."
        )

    if not window.force_foreground(dialog):
        raise ExportFailed("could not bring the export dialog forward")

    _set_parameters(dialog, resolution=resolution, format=format,
                    framerate=framerate, log=note)
    if title:
        _set_title(dialog, title, lambda: capture_mod.grab(dialog), log=note)
    if output_dir:
        probe = capture_mod.grab(dialog)
        offset = _row_offset(probe.image, "label_exportto", FOLDER_BUTTON_X)
        note(folder_picker.set_export_directory(
            dialog, Path(output_dir), capture=lambda: capture_mod.grab(dialog),
            open_button_offset=offset))

    # Locate the confirm button only now. Setting a parameter changes the
    # layout, so a position measured before that step can be stale — and a
    # click aimed at a stale position is how a run reports "screen changed"
    # while never actually starting an export.
    confirm_shot = capture_mod.grab(dialog)
    confirm = locate.locate(
        confirm_shot.image,
        elements.element("export_dialog", "confirm_export_button"),
        confirm_shot,
    )
    note(f"确认 button at {confirm.screen_point} (score {confirm.score:.3f})")
    _require_on_top(dialog, confirm.screen_point, "确认 button")

    dirs = verify.export_dirs(Path(output_dir) if output_dir else None)
    before_outputs = verify.snapshot_outputs(dirs)
    outcome, _ = input_mod.click_and_confirm(
        *confirm.screen_point, capture=lambda: capture_mod.grab(dialog).image
    )
    note(f"clicked 确认: {outcome.note}")
    if not outcome.changed:
        raise ExportFailed("clicking 确认 changed nothing on screen")

    if not wait:
        result["exported"] = True
        note("asked not to wait; stopping after the verified click")
        return result

    def report(elapsed: float) -> None:
        # Report only files that are new relative to the baseline. Printing the
        # newest file in the directory instead made every failed run read like
        # a successful one, because the previous export was still sitting
        # there — which cost real time to notice.
        candidate = verify.new_output(before_outputs, verify.snapshot_outputs(dirs))
        tail = (f"  new={candidate.name} ({candidate.stat().st_size / 1e6:.1f}MB)"
                if candidate else "  (no new file yet)")
        log(f"  still rendering, {elapsed:.0f}s elapsed{tail}")

    produced = verify.wait_for_output(before_outputs, dirs, since=time.time(),
                                      timeout=timeout, progress=report)
    if produced is None:
        raise ExportFailed(f"no new media file appeared within {timeout:.0f}s")
    if not verify.wait_until_stable(produced, timeout=min(timeout, 900)):
        raise ExportFailed(f"the file never stopped growing: {produced}")

    result["output"] = str(produced)
    result["size_bytes"] = produced.stat().st_size
    result["exported"] = True
    note(f"exported {produced} ({produced.stat().st_size / 1e6:.2f} MB)")

    if close:
        # 发布 sits next to 关闭, so this is the one step that must never be a
        # coordinate guess. dismiss_success_dialog refuses rather than clicking
        # anything it is not sure about.
        note(export_action.dismiss_success_dialog())

    return result
