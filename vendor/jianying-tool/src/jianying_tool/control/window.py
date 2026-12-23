"""Find and activate Jianying's windows.

Handles are never cached. Measured on this machine, the main window handle
changes when the app moves from the home page to the editor (2557404 became
920922), and the old handle stays alive but hidden — capturing it yields a
silently all-black image rather than an error. The same window also reports a
degenerate rect at (-32000,-32000) while minimised.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass

try:
    import win32con
    import win32gui
except ModuleNotFoundError:  # geometry helpers remain importable on macOS
    win32con = None
    win32gui = None

_u32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None
_k32 = ctypes.windll.kernel32 if hasattr(ctypes, "windll") else None

SW_RESTORE = 9
# HWND values must be typed. Passing a bare -1 reaches the 64-bit HWND
# parameter as a 32-bit int and SetWindowPos silently does nothing, which
# looks exactly like "the window refused to move" — it did not; the call was
# malformed.
HWND_TOP = wintypes.HWND(0)
HWND_TOPMOST = wintypes.HWND(-1)
HWND_NOTOPMOST = wintypes.HWND(-2)
SWP_NOMOVE, SWP_NOSIZE, SWP_SHOWWINDOW = 0x0002, 0x0001, 0x0040

MAIN_WINDOW_TITLE = "剪映专业版"
EDITOR_MIN_SIZE = (400, 300)
OFFSCREEN_X = -10000


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    rect: tuple[int, int, int, int]
    client_origin: tuple[int, int]
    visible: bool
    minimised: bool

    @property
    def size(self) -> tuple[int, int]:
        left, top, right, bottom = self.rect
        return right - left, bottom - top

    @property
    def frame_offset(self) -> tuple[int, int]:
        """Client origin relative to the window rect's top-left."""
        return (self.client_origin[0] - self.rect[0],
                self.client_origin[1] - self.rect[1])


def _describe(hwnd: int) -> WindowInfo | None:
    if win32gui is None or _u32 is None:
        return None
    try:
        title = win32gui.GetWindowText(hwnd)
        rect = win32gui.GetWindowRect(hwnd)
        origin = win32gui.ClientToScreen(hwnd, (0, 0))
    except Exception:
        return None
    return WindowInfo(
        hwnd=hwnd,
        title=title,
        rect=rect,
        client_origin=origin,
        visible=bool(_u32.IsWindowVisible(hwnd)),
        minimised=bool(_u32.IsIconic(hwnd)),
    )


def find_all(title: str = MAIN_WINDOW_TITLE) -> list[WindowInfo]:
    """Every top-level window carrying `title`, in whatever state."""
    if win32gui is None:
        return []
    found: list[WindowInfo] = []

    def callback(hwnd, _):
        info = _describe(hwnd)
        if info is not None and info.title == title:
            found.append(info)

    win32gui.EnumWindows(callback, None)
    return found


def _is_usable(info: WindowInfo) -> bool:
    if not info.visible or info.minimised:
        return False
    if info.rect[0] < OFFSCREEN_X:
        return False
    width, height = info.size
    return width >= EDITOR_MIN_SIZE[0] and height >= EDITOR_MIN_SIZE[1]


def resolve(title: str = MAIN_WINDOW_TITLE, *, restore: bool = True) -> WindowInfo:
    """The largest usable window with this title, restoring it if minimised.

    Restoring rather than filtering is deliberate: a minimised app otherwise
    makes the tool unusable, and a minimised window reports a rect that would
    silently produce nonsense coordinates.
    """
    candidates = find_all(title)
    if not candidates:
        raise LookupError(f"no window titled {title!r}")

    usable = [c for c in candidates if _is_usable(c)]
    if usable:
        return max(usable, key=lambda c: c.size[0] * c.size[1])

    if restore:
        for candidate in sorted(candidates, key=lambda c: c.size[0] * c.size[1],
                                reverse=True):
            if candidate.minimised:
                _u32.ShowWindow(candidate.hwnd, SW_RESTORE)
                time.sleep(1.2)
                refreshed = _describe(candidate.hwnd)
                if refreshed and _is_usable(refreshed):
                    return refreshed

    states = ", ".join(
        f"hwnd={c.hwnd} visible={c.visible} minimised={c.minimised} size={c.size}"
        for c in candidates
    )
    raise LookupError(f"no usable window titled {title!r} ({states})")


def is_foreground(hwnd: int) -> bool:
    if _u32 is None:
        return False
    return _u32.GetForegroundWindow() == hwnd


def is_topmost(hwnd: int) -> bool:
    if _u32 is None or win32gui is None or win32con is None:
        return False
    return bool(win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
                & win32con.WS_EX_TOPMOST)


def unpin(hwnd: int) -> bool:
    """Drop the always-on-top flag, if something set it.

    This tool used to set HWND_TOPMOST and never take it back, which left
    Jianying pinned above every other application for the rest of the session.
    Worse, a topmost window outranks its own dialogs: the export dialog is not
    topmost, so WindowFromPoint answered with the editor for points plainly
    inside the dialog, and `_require_on_top` then refused to click anything on
    it. Clearing the flag put every hit test back.
    """
    if not is_topmost(hwnd):
        return False
    _u32.SetWindowPos(wintypes.HWND(hwnd), HWND_NOTOPMOST, 0, 0, 0, 0,
                      SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
    return True


VK_MENU = 0x12
KEYEVENTF_KEYUP = 0x0002


def _attach_and_raise(hwnd: int) -> bool:
    """The input-queue route: attach to the foreground thread, then raise.

    HWND_TOP, not HWND_TOPMOST. Raising within the normal band is enough to be
    on top at the click point, and it does not leave the window stuck above
    every other application.
    """
    foreground = _u32.GetForegroundWindow()
    pid = wintypes.DWORD()
    foreground_thread = _u32.GetWindowThreadProcessId(foreground, ctypes.byref(pid))
    our_thread = _k32.GetCurrentThreadId()
    attached = bool(_u32.AttachThreadInput(our_thread, foreground_thread, True))
    try:
        _u32.SetWindowPos(wintypes.HWND(hwnd), HWND_TOP, 0, 0, 0, 0,
                          SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
        raised = bool(_u32.SetForegroundWindow(hwnd))
        _u32.BringWindowToTop(hwnd)
    finally:
        if attached:
            _u32.AttachThreadInput(our_thread, foreground_thread, False)
    return raised


def _alt_unlock_and_raise(hwnd: int) -> bool:
    """The keyboard route, for when the input-queue route is unavailable.

    AttachThreadInput fails outright against some foreground windows —
    measured against a Flutter app's window, where it returned false and
    SetForegroundWindow was then refused, leaving every click a no-op with no
    error anywhere. Tapping ALT first satisfies the same guard from the other
    side: Windows permits a foreground change when it follows keyboard input.
    """
    _u32.keybd_event(VK_MENU, 0, 0, 0)
    _u32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.1)
    _u32.SetWindowPos(wintypes.HWND(hwnd), HWND_TOP, 0, 0, 0, 0,
                      SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
    raised = bool(_u32.SetForegroundWindow(hwnd))
    _u32.BringWindowToTop(hwnd)
    return raised


def force_foreground(hwnd: int, *, attempts: int = 4) -> bool:
    """Raise a window to the foreground, working around Windows' guard.

    SetForegroundWindow is silently ignored when called from a process that
    does not already own the foreground, and a click delivered to a window
    that is not in front lands on whatever is. Two independent routes are
    tried because each has a case where it does not apply.
    """
    _u32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD)
    ]
    # Before the early return below, not after. A window left topmost by an
    # earlier run is already the foreground and would return True here while
    # still outranking its own dialogs.
    unpin(hwnd)
    for attempt in range(attempts):
        if is_foreground(hwnd):
            return True
        # Alternate the routes: which one works depends on the window that
        # currently holds the foreground, and that changes between attempts.
        if attempt % 2 == 0:
            _attach_and_raise(hwnd)
        else:
            _alt_unlock_and_raise(hwnd)
        time.sleep(0.6)
    return is_foreground(hwnd)


def virtual_screen() -> tuple[int, int, int, int]:
    """The virtual desktop rectangle, spanning every monitor.

    SM_*VIRTUALSCREEN rather than SM_CXSCREEN: a second monitor to the left
    gives negative coordinates, and reading only the primary screen would call
    those points unreachable when they are fine.
    """
    if _u32 is None:
        # Desktop export is deliberately disabled on macOS, but keeping this
        # geometry helper useful lets callers validate points and lets the
        # screenshot-analysis test suite run there without importing Win32.
        try:
            from AppKit import NSScreen
            frame = NSScreen.mainScreen().frame()
            return (0, 0, int(frame.size.width), int(frame.size.height))
        except (ImportError, AttributeError):
            return (0, 0, 1, 1)
    return (
        _u32.GetSystemMetrics(76),   # SM_XVIRTUALSCREEN
        _u32.GetSystemMetrics(77),   # SM_YVIRTUALSCREEN
        _u32.GetSystemMetrics(78),   # SM_CXVIRTUALSCREEN
        _u32.GetSystemMetrics(79),   # SM_CYVIRTUALSCREEN
    )


def is_on_screen(x: int, y: int) -> bool:
    """Whether a point can receive a click at all."""
    left, top, width, height = virtual_screen()
    return left <= x < left + width and top <= y < top + height


def top_window_at(x: int, y: int) -> int:
    """Root window under a screen point — i.e. what a click would land on."""
    if _u32 is None:
        raise RuntimeError("desktop window hit-testing is only available on Windows")
    _u32.WindowFromPoint.restype = wintypes.HWND
    _u32.WindowFromPoint.argtypes = [wintypes.POINT]
    hwnd = _u32.WindowFromPoint(wintypes.POINT(x, y))
    return _u32.GetAncestor(hwnd, 2)  # GA_ROOT
