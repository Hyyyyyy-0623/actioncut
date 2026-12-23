from __future__ import annotations

import os
import re
import sys
from pathlib import Path


def _localappdata() -> Path:
    configured = os.environ.get("LOCALAPPDATA")
    return Path(configured) if configured else Path.home() / "AppData" / "Local"


def _jianying_base() -> Path:
    """Where the Jianying installer puts things by default."""
    if sys.platform == "darwin":
        # The macOS app is sandboxed, but Jianying deliberately stores its
        # user-visible working data in Movies rather than under Library.  The
        # same layout is used by both the Intel and Apple Silicon builds.
        visible = Path.home() / "Movies" / "JianyingPro"
        sandboxed = (Path.home() / "Library" / "Containers" / "com.lemon.lvpro"
                     / "Data" / "Movies" / "JianyingPro")
        return visible if visible.exists() or not sandboxed.exists() else sandboxed
    return _localappdata() / "JianyingPro"


def _mac_app_candidates() -> tuple[Path, ...]:
    """Known locations/names used by Jianying's macOS distribution."""
    names = ("VideoFusion-macOS.app", "JianyingPro.app", "剪映专业版.app")
    roots = (Path("/Applications"), Path.home() / "Applications")
    return tuple(root / name for root in roots for name in names)

# Jianying stores draft-internal media behind a macro instead of a real path,
# e.g. "##_draftpath_placeholder_<uuid>_##/frame.jpg". The app strips it when
# it opens the file, so anything checking whether a material exists on disk has
# to strip it too, or every freeze frame looks like a missing file.
_DRAFT_PATH_MACRO = re.compile(r"^##_draftpath_placeholder_[0-9A-Fa-f-]+_##[/\\]?")


def resolve_material_path(draft_dir: Path, raw: str | None) -> Path | None:
    """Resolve a material path from a draft against the draft folder.

    Handles both plain relative paths and Jianying's ``draftpath_placeholder``
    macro. Returns ``None`` when there is no path to resolve.
    """
    if not raw:
        return None
    normalized = _DRAFT_PATH_MACRO.sub("", str(raw)).replace("\\", os.sep)
    candidate = Path(normalized)
    return candidate if candidate.is_absolute() else Path(draft_dir) / candidate


def install_root() -> Path:
    """The local Jianying installation root for the current platform.

    On Windows this is the ``Apps`` directory containing versioned folders.
    On macOS it is the application bundle itself (currently distributed as
    ``VideoFusion-macOS.app`` despite presenting itself as Jianying Pro).
    """
    configured = os.environ.get("JIANYING_INSTALL_ROOT")
    if configured:
        return Path(configured).expanduser()
    if sys.platform == "darwin":
        return next((path for path in _mac_app_candidates() if path.is_dir()),
                    _mac_app_candidates()[0])
    return _jianying_base() / "Apps"


def draft_root() -> Path:
    """The `com.lveditor.draft` directory holding the user's projects."""
    configured = os.environ.get("JIANYING_DRAFT_ROOT")
    return (Path(configured).expanduser() if configured
            else _jianying_base() / "User Data" / "Projects" / "com.lveditor.draft")


def cache_root() -> Path:
    """The app's downloaded-resource cache on the current platform."""
    configured = os.environ.get("JIANYING_CACHE_ROOT")
    return (Path(configured).expanduser() if configured
            else _jianying_base() / "User Data" / "Cache")
