"""Drive the Jianying Pro editor from outside the process.

Jianying 11.x is a Qt/QML application whose window exposes no UI Automation
tree at all — a probe finds zero child controls, while the same probe reads a
standard Win32 window fine. Everything here therefore works from screenshots
and synthetic input, with the design constraints that follow from that:

* the window handle is re-resolved before every action, because it changes
  between pages and the stale one fails silently rather than loudly
* elements are located by template matching, because the layout is not linear
  under resize — the sidebar stays put, a right-anchored button tracks the
  window edge, and the circular tool row moves non-monotonically
* page state is decided by anchor matching, because the window title and the
  set of visible windows carry no page information at all
* every action asserts a precondition and verifies a postcondition, and
  refuses to act when state is unknown rather than clicking on a guess

`export_draft` is the entry point almost everything wants. The modules beneath
it are the machinery, and are worth importing directly when a caller needs one
step rather than the whole run — locating a control, or checking which page the
editor is showing.
"""

from __future__ import annotations

from .errors import ControlError

# Every platform/control step raises a ControlError subclass.  Keep the public
# catch-all as the base class so the lazy Windows backend's specific failures
# are caught as well as the macOS availability error below.
ExportFailed = ControlError


def export_draft(*args, **kwargs):
    """Load the desktop-control backend only when an export is requested.

    Keeping Win32 imports out of package import time is important on macOS:
    every draft-editing and MCP command remains usable there even though the
    screenshot templates for desktop export are currently Windows-specific.
    """
    import sys

    if sys.platform == "darwin":
        from .macos import export_draft as _export_draft
    elif sys.platform == "win32":
        from .api import export_draft as _export_draft
    else:
        raise ExportFailed("Jianying desktop export requires Windows or macOS")

    return _export_draft(*args, **kwargs)

__all__ = ["ExportFailed", "ControlError", "export_draft"]
