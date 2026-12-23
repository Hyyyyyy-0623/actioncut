"""Screenshot a window, working around a per-window quirk in PrintWindow.

``PrintWindow`` with ``PW_RENDERFULLCONTENT`` is the right default because it
renders the window rather than copying the screen, so an occluded window still
captures correctly. But its behaviour is not uniform across Jianying's windows,
measured on this machine:

    window              flag=2 (RENDERFULLCONTENT)   flag=0
    editor main         content                      content
    share dialog        all black                    content
    another dialog      all black                    blank white image

So capture tries several methods and keeps the first whose result actually
looks like content. A plain "is it non-uniform" test is not enough — a white
image with a black rectangle scores std=39.6 and would sail through it.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image

try:  # Imported lazily enough for image-validation helpers to work on macOS.
    import win32gui
    import win32ui
except ModuleNotFoundError:  # pragma: no cover - selected by the host platform
    win32gui = None
    win32ui = None

PW_RENDERFULLCONTENT = 0x00000002


@dataclass(frozen=True)
class Capture:
    image: Image.Image
    method: str
    origin: tuple[int, int]     # client origin in screen coordinates
    size: tuple[int, int]

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        """Convert a window-relative point to a screen point.

        Uses the client origin rather than the window rect: a maximised
        frameless window reports (-8,-8)-(1928,1040) while its client origin
        is (0,0), so rect-based maths is off by 8px.
        """
        return int(round(self.origin[0] + x)), int(round(self.origin[1] + y))


def _is_plausible_content(image: Image.Image) -> tuple[bool, str]:
    """Reject captures that cannot be rendered window content.

    Three distinct artefacts have been observed in practice, each of which
    defeated a weaker check:

    * all black — a hidden or stale window handle
    * a blank white image with one black rectangle — std 39.6, so any
      "std > 2 means we got something" test waves it through
    * near black (mean 0.74, std 7.6) — a layered window, which PrintWindow
      cannot render at all; WS_EX_LAYERED windows come back empty

    The mean check is what catches the last one. Real UI on this app sits
    around mean 28-65, so an image averaging under 5 is not a dark theme, it
    is nothing.
    """
    grey = np.asarray(image.convert("L"), dtype=np.uint8)
    if grey.size == 0:
        return False, "empty image"

    lo, hi = float(grey.min()), float(grey.max())
    mean = float(grey.mean())
    spread = hi - lo
    std = float(grey.std())
    unique_fraction = len(np.unique(grey)) / 256.0

    if mean < 5.0:
        return False, f"essentially black (mean={mean:.2f})"
    if mean > 250.0:
        return False, f"essentially white (mean={mean:.2f})"
    if std < 2.0:
        return False, f"flat (std={std:.2f}, range={lo:.0f}-{hi:.0f})"
    if spread < 40:
        return False, f"too little dynamic range (range={lo:.0f}-{hi:.0f})"
    if unique_fraction < 0.10:
        return False, f"only {unique_fraction:.0%} distinct tones present"
    return True, "ok"


def _print_window(hwnd: int, width: int, height: int, flag: int) -> Image.Image:
    if win32gui is None or win32ui is None:
        raise RuntimeError("native window capture is only available on Windows")
    window_dc = win32gui.GetWindowDC(hwnd)
    try:
        src = win32ui.CreateDCFromHandle(window_dc)
        dst = src.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        try:
            bitmap.CreateCompatibleBitmap(src, width, height)
            dst.SelectObject(bitmap)
            _user32().PrintWindow(hwnd, dst.GetSafeHdc(), flag)
            info = bitmap.GetInfo()
            raw = bitmap.GetBitmapBits(True)
            return Image.frombuffer(
                "RGB", (info["bmWidth"], info["bmHeight"]), raw, "raw", "BGRX", 0, 1
            ).copy()
        finally:
            win32gui.DeleteObject(bitmap.GetHandle())
            dst.DeleteDC()
            src.DeleteDC()
    finally:
        win32gui.ReleaseDC(hwnd, window_dc)


def _user32():
    import ctypes

    return ctypes.windll.user32


def grab(hwnd: int, *, allow_screen_fallback: bool = True) -> Capture:
    """Capture a window, trying several render methods in order.

    ``allow_screen_fallback`` gates the last resort, which copies the screen
    and therefore sees whatever is on top. It is only used when every native
    method fails, and the returned ``method`` says so, so callers can treat the
    result as less trustworthy.
    """
    if win32gui is None:
        raise RuntimeError("Jianying desktop window capture is only available on Windows")
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise ValueError(f"window {hwnd} has a degenerate rect ({width}x{height})")

    origin = win32gui.ClientToScreen(hwnd, (0, 0))
    attempts: list[tuple[str, Image.Image]] = []
    reasons: list[str] = []

    for flag in (PW_RENDERFULLCONTENT, 0):
        try:
            image = _print_window(hwnd, width, height, flag)
        except Exception as exc:  # pragma: no cover - depends on live window
            reasons.append(f"PrintWindow(flag={flag}) raised {exc!r}")
            continue
        attempts.append((f"PrintWindow(flag={flag})", image))
        ok, why = _is_plausible_content(image)
        if ok:
            return Capture(image, f"PrintWindow(flag={flag})", origin, (width, height))
        reasons.append(f"PrintWindow(flag={flag}): {why}")

    if allow_screen_fallback:
        from PIL import ImageGrab

        image = ImageGrab.grab(bbox=(left, top, right, bottom)).convert("RGB")
        ok, why = _is_plausible_content(image)
        if ok:
            return Capture(image, "screen-grab (occlusion sensitive)", origin, (width, height))
        reasons.append(f"screen grab: {why}")

    detail = "; ".join(reasons)
    raise RuntimeError(f"no usable capture of window {hwnd}: {detail}")
