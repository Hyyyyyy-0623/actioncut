from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .paths import install_root
from .vendor.draft_crypto import DraftCryptoError, decrypt_draft_bytes


class DraftDecodeError(RuntimeError):
    """The draft is neither readable JSON nor decodable with the local codec."""


def resolve_jianying_version_dir(root: Path | None = None) -> Path:
    """Find the directory containing the platform's videoeditor library."""
    configured = os.environ.get("JY_INSTALL_DIR")
    if configured:
        path = Path(configured).expanduser().resolve()
        resolved = _codec_directory(path)
        if resolved is not None:
            return resolved
        raise DraftDecodeError(
            f"JY_INSTALL_DIR does not contain the Jianying videoeditor library: {path}"
        )
    base = (root or install_root()).resolve()
    direct = _codec_directory(base)
    if direct is not None:
        return direct
    candidates = [path.parent for path in base.glob("*/videoeditor.dll") if path.is_file()]
    if not candidates:
        library = "libvideoeditor.dylib" if sys.platform == "darwin" else "videoeditor.dll"
        raise DraftDecodeError(f"No Jianying installation containing {library} found under {base}")
    return sorted(candidates, key=lambda path: path.name, reverse=True)[0]


def _codec_directory(path: Path) -> Path | None:
    """Normalize an app bundle, Frameworks folder, or library to its folder."""
    if path.is_file() and path.name in {"videoeditor.dll", "libvideoeditor.dylib"}:
        return path.parent
    if (path / "videoeditor.dll").is_file() or (path / "libvideoeditor.dylib").is_file():
        return path
    mac_locations = (
        path / "Contents" / "Frameworks",
        path / "Frameworks",
    )
    for folder in mac_locations:
        if (folder / "libvideoeditor.dylib").is_file():
            return folder
    return None


def _looks_encoded(raw: bytes) -> bool:
    sample = b"".join(raw.split())
    if len(sample) < 32 or len(sample) % 4:
        return False
    try:
        base64.b64decode(sample, validate=True)
    except Exception:
        return False
    return True


def decode_bytes(raw: bytes, *, install_dir: Path | None = None) -> tuple[dict[str, Any], str]:
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        if not _looks_encoded(raw):
            raise DraftDecodeError("draft_content.json is not plaintext JSON or a supported encoded payload")
        try:
            decoded = decrypt_draft_bytes(raw, jy_install_dir=install_dir or resolve_jianying_version_dir())
            data = json.loads(decoded.decode("utf-8-sig"))
        except (DraftCryptoError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DraftDecodeError(f"local Jianying codec could not decode the draft: {exc}") from exc
        format_name = "jianying-native"
    else:
        format_name = "json"
    if not isinstance(data, dict):
        raise DraftDecodeError("draft_content.json top level must be an object")
    return data, format_name


def decode_file(path: Path, *, install_dir: Path | None = None) -> tuple[dict[str, Any], str]:
    return decode_bytes(path.read_bytes(), install_dir=install_dir)


def project_content_path(project: Path) -> Path:
    """Return the timeline file used by this Jianying installation.

    Jianying Pro 5.x on macOS stores the editable timeline in the plaintext
    ``draft_info.json`` file.  Newer/Windows builds use
    ``draft_content.json`` (sometimes encrypted).  Prefer the native macOS
    file when it exists while retaining the newer format as the fallback.
    """
    project = project.resolve()
    names = (
        ("draft_info.json", "draft_content.json")
        if sys.platform == "darwin"
        else ("draft_content.json", "draft_info.json")
    )
    for name in names:
        candidate = project / name
        if candidate.is_file():
            return candidate
    return project / names[0]


def encode_bytes(data: dict[str, Any], format_name: str, *, install_dir: Path | None = None) -> bytes:
    serialized = json.dumps(data, ensure_ascii=False, indent=4).encode("utf-8")
    if format_name == "json":
        return serialized
    if format_name == "jianying-native":
        from .vendor.draft_crypto import encrypt_draft_bytes

        try:
            return encrypt_draft_bytes(serialized, jy_install_dir=install_dir or resolve_jianying_version_dir())
        except DraftCryptoError as exc:
            raise DraftDecodeError(f"local Jianying codec could not encode the draft: {exc}") from exc
    raise DraftDecodeError(f"unsupported draft format: {format_name}")


def _project_documents(project: Path) -> list[Path]:
    root_path = project_content_path(project)
    if not root_path.is_file():
        raise FileNotFoundError(f"draft content file not found: {root_path}")
    paths = [root_path]
    layout_path = project / "timeline_layout.json"
    if layout_path.is_file():
        try:
            layout = json.loads(layout_path.read_text(encoding="utf-8-sig"))
            timeline_id = layout.get("activeTimeline") if isinstance(layout, dict) else None
            if isinstance(timeline_id, str) and timeline_id:
                active = (project / "Timelines" / timeline_id / "draft_content.json").resolve()
                if active.is_relative_to(project.resolve()) and active.is_file():
                    paths.append(active)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
    return list(dict.fromkeys(paths))


def update_project_json(project: Path, mutator) -> dict[str, Any]:
    """Safely update root and active-timeline draft files in one logical operation."""
    project = project.resolve()
    paths = _project_documents(project)
    snapshots = [path.read_bytes() for path in paths]
    decoded = [decode_bytes(snapshot) for snapshot in snapshots]
    primary, _ = decoded[0]
    for other, _ in decoded[1:]:
        if other.get("id") != primary.get("id") or other != primary:
            raise DraftDecodeError("root and active timeline draft files differ; refresh the project before editing")
    import copy

    updated = copy.deepcopy(primary)
    mutator(updated)
    encoded = [encode_bytes(updated, format_name) for _, format_name in decoded]
    # Verify every output before touching the user's files.
    for payload, (_, format_name) in zip(encoded, decoded):
        check, _ = decode_bytes(payload, install_dir=None)
        if check != updated:
            raise DraftDecodeError("draft codec round-trip validation failed")
    for path, snapshot in zip(paths, snapshots):
        if path.read_bytes() != snapshot:
            raise DraftDecodeError(f"draft changed while it was being edited: {path}")
    backup_dir = project / ".jianying-tool-backups" / uuid.uuid4().hex
    staged: list[tuple[Path, Path]] = []
    try:
        for path, payload, snapshot in zip(paths, encoded, snapshots):
            backup_dir.mkdir(parents=True, exist_ok=True)
            relative = path.relative_to(project)
            backup_path = backup_dir / relative
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            backup_path.write_bytes(snapshot)
            with tempfile.NamedTemporaryFile("wb", delete=False, dir=path.parent, suffix=".jytool.tmp") as temp:
                temp.write(payload)
                temp_path = Path(temp.name)
            staged.append((temp_path, path))
        for path, snapshot in zip(paths, snapshots):
            if path.read_bytes() != snapshot:
                raise DraftDecodeError(f"draft changed while it was being edited: {path}")
        for temp_path, path in staged:
            os.replace(temp_path, path)
    finally:
        for temp_path, _ in staged:
            if temp_path.exists():
                temp_path.unlink()
    return updated
