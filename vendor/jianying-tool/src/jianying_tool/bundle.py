from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .metadata import read_draft_identity, write_draft_meta_info


def _walk(value: Any):
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)
    elif isinstance(value, str):
        yield value


def _replace(value: Any, replacements: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: _replace(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace(item, replacements) for item in value]
    if isinstance(value, str):
        return replacements.get(value, value)
    return value


def bundle_draft(source: Path, target: Path) -> dict[str, object]:
    """Copy a readable draft and package referenced local media beside it."""
    source = source.resolve()
    target = target.resolve()
    content = source / "draft_content.json"
    if not source.is_dir() or not content.is_file():
        raise FileNotFoundError(f"Readable draft directory not found: {source}")
    if target.exists():
        raise FileExistsError(f"Target already exists: {target}")

    shutil.copytree(source, target)
    data = json.loads((target / "draft_content.json").read_text(encoding="utf-8"))
    media_dir = target / "media"
    replacements: dict[str, str] = {}
    packaged: list[str] = []
    unresolved: list[str] = []
    for value in sorted(set(_walk(data))):
        candidate = Path(value)
        if not candidate.is_file() or not candidate.is_absolute() or candidate.is_relative_to(source):
            continue
        destination = media_dir / candidate.name
        if destination.exists() and destination.stat().st_size != candidate.stat().st_size:
            destination = media_dir / f"{candidate.stem}_{len(packaged)}{candidate.suffix}"
        media_dir.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(candidate, destination)
        except OSError:
            unresolved.append(value)
            continue
        replacements[value] = str(destination)
        packaged.append(str(destination))

    (target / "draft_content.json").write_text(
        json.dumps(_replace(data, replacements), ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    # copytree carried the source's draft_meta_info.json across, so the copy
    # would otherwise claim the original's identity: same draft_id, and the
    # original's name in draft_name. Jianying keys its index on that id.
    if read_draft_identity(target).get("readable"):
        write_draft_meta_info(target, root=target.parent)
    return {"source": str(source), "target": str(target), "packaged_media": packaged, "unresolved": unresolved}
