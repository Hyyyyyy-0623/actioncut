"""The one error type callers of this package need to know about.

Five modules each declared their own RuntimeError subclass — ExportFailed,
OpenDraftFailed, DropdownFailed, FolderPickerFailed, ElementNotFound — and they
describe genuinely different steps, which is worth keeping: a traceback should
say whether the export dialog was refused or a popup would not commit.

But a caller should not have to import five names to catch "driving the app did
not work", and forgetting one is easy. They all inherit from ControlError, so
that single name catches every way this package can refuse.
"""

from __future__ import annotations


class ControlError(RuntimeError):
    """Base for every failure raised while driving the Jianying window."""
