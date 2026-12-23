"""Jianying automation toolkit."""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _package_version

from . import _pyjy_compat as _compat

# Read the installed metadata instead of repeating the number here: a hardcoded
# string silently disagrees with the package the moment the version is bumped,
# and `--version` is exactly where that goes unnoticed.
try:
    __version__ = _package_version("jianying-tool")
except PackageNotFoundError:      # imported straight from a checkout, not installed
    __version__ = "unknown"

# Must run before any draft is loaded through pyJianYingDraft.
_compat.apply()
