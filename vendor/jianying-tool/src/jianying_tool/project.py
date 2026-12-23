from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path

from .metadata import read_draft_identity, write_draft_meta_info
from .timeline import _project


def set_draft_cover(root: Path, name: str, image: Path) -> Path:
    """Convert an image to the cover file used by Jianying draft cards."""
    image = image.resolve()
    if not image.is_file():
        raise FileNotFoundError(f"Cover image not found: {image}")
    if image.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
        raise ValueError("cover requires a JPG, JPEG, PNG, WEBP, or BMP image")
    project = _project(root, name)
    try:
        from PIL import Image
    except ModuleNotFoundError as exc:
        raise RuntimeError("Pillow is required for cover conversion; run: python -m pip install Pillow") from exc
    destination = project / "draft_cover.jpg"
    temporary = project / f".draft_cover.{uuid.uuid4().hex}.tmp"
    try:
        if destination.is_file():
            backup_dir = project / ".jianying-tool-backups" / "covers"
            backup_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destination, backup_dir / f"draft_cover-{uuid.uuid4().hex}.jpg")
        with Image.open(image) as source:
            source.convert("RGB").save(temporary, format="JPEG", quality=95, optimize=True)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    # Only rewrite identity for metas we can read; Jianying-encoded ones are
    # left alone so we never clobber fields it owns.
    if read_draft_identity(project).get("readable"):
        write_draft_meta_info(project, root=root)
    return destination
