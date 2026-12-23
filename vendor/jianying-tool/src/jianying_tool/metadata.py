"""Identity fields for ``draft_meta_info.json``.

pyJianYingDraft's ``DraftFolder.create_draft`` copies a static template and
stops there, so every draft it creates carries the *same* hardcoded
``draft_id`` and empty ``draft_name`` / ``draft_fold_path`` fields.  Jianying
keys its draft index on ``draft_id``; a folder whose id does not match the
index entry for its name is refused with "草稿内容已损坏".  Copying a draft
directory has the mirror-image problem: the copy inherits the original's
identity verbatim.

Everything here exists to give each draft its own identity at the moment we
create or copy it, instead of leaving it to Jianying to repair on first sight.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path


def _read_template() -> dict:
    try:
        from pyJianYingDraft import assets
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "pyJianYingDraft is not installed; run: python -m pip install -e ."
        ) from exc
    path = Path(assets.get_asset_path("DRAFT_META_TEMPLATE"))
    return json.loads(path.read_text(encoding="utf-8"))


def write_draft_meta_info(draft_dir: Path, *, root: Path) -> Path:
    """Write a fresh identity for ``draft_dir`` and return the file written.

    Both paths use the current platform's native absolute-path spelling.
    """
    draft_dir = draft_dir.resolve()
    root = root.resolve()
    destination = draft_dir / "draft_meta_info.json"
    existing = None
    if destination.is_file():
        try:
            candidate = json.loads(destination.read_text(encoding="utf-8"))
            if (
                isinstance(candidate, dict)
                and candidate.get("draft_name") == draft_dir.name
                and candidate.get("draft_fold_path") in {str(draft_dir), draft_dir.as_posix()}
            ):
                existing = candidate
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
    meta = existing or _read_template()
    if existing is None:
        meta["draft_id"] = str(uuid.uuid4()).upper()
    meta["draft_name"] = draft_dir.name
    meta["draft_fold_path"] = draft_dir.as_posix()
    meta["draft_root_path"] = str(root)
    cover = draft_dir / "draft_cover.jpg"
    meta["draft_cover"] = cover.name if cover.is_file() else ""

    # The home screen reads duration and material size from this small index
    # file without opening the timeline.  The upstream template leaves both
    # values at zero/static defaults, which made valid generated drafts appear
    # as 00:00 on macOS.
    from .native_codec import project_content_path

    content_path = project_content_path(draft_dir)
    if content_path.is_file():
        try:
            from .native_codec import decode_file

            content, _ = decode_file(content_path)
            meta["tm_duration"] = int(content.get("duration") or 0)
        except (OSError, RuntimeError, ValueError, TypeError):
            pass
    media_dir = draft_dir / "media"
    if media_dir.is_dir():
        try:
            meta["draft_timeline_materials_size_"] = sum(
                path.stat().st_size for path in media_dir.rglob("*") if path.is_file()
            )
        except OSError:
            pass

    destination.write_text(
        json.dumps(meta, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return destination


def read_draft_identity(draft_dir: Path) -> dict:
    """Best-effort read of a draft's identity, for diagnostics."""
    path = draft_dir / "draft_meta_info.json"
    if not path.is_file():
        return {"readable": False, "reason": "draft_meta_info.json is missing"}
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"readable": False, "reason": "encoded by Jianying"}
    return {
        "readable": True,
        "draft_id": meta.get("draft_id"),
        "draft_name": meta.get("draft_name"),
        "draft_fold_path": meta.get("draft_fold_path"),
        "draft_root_path": meta.get("draft_root_path"),
        "draft_cover": meta.get("draft_cover"),
    }
