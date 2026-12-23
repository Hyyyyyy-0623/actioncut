from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .scan import load_index
from .util import (
    ActionCutError,
    ensure_project,
    find_ffmpeg,
    now_iso,
    read_json,
    run_process,
    safe_name,
    sha256_file,
    stamp,
    write_json,
)


VENDOR_SRC = Path(__file__).resolve().parent.parent / "vendor" / "jianying-tool" / "src"


def _candidate_install_roots() -> list[Path]:
    candidates: list[Path] = []
    configured = os.environ.get("JIANYING_INSTALL_ROOT")
    if configured:
        candidates.append(Path(configured).expanduser())
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates += [Path(local) / "JianyingPro" / "Apps", Path(local) / "JianyingPro"]
    candidates += [Path(r"D:\JianyingPro"), Path(r"C:\JianyingPro"), Path(r"C:\Program Files\JianyingPro")]
    return candidates


def find_jianying_install() -> Path:
    for root in _candidate_install_roots():
        if not root.is_dir():
            continue
        if (root / "videoeditor.dll").is_file() or (root / "JianyingPro.exe").is_file():
            return root.resolve()
        if any(root.glob("*/videoeditor.dll")) or any(root.glob("*/JianyingPro.exe")):
            return root.resolve()
    raise ActionCutError("找不到剪映专业版安装目录。可设置 JIANYING_INSTALL_ROOT 指向包含 videoeditor.dll 的安装目录。")


def _index_path() -> Path:
    configured = os.environ.get("ACTIONCUT_JY_INDEX")
    if configured:
        return Path(configured).expanduser()
    local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    return local / "JianyingPro" / "User Data" / "Projects" / "com.lveditor.draft" / "root_meta_info.json"


def find_draft_root() -> Path:
    configured = os.environ.get("JIANYING_DRAFT_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    index = _index_path()
    if index.is_file():
        try:
            data = read_json(index)
            counts: dict[str, int] = {}
            for entry in data.get("all_draft_store", []) or []:
                root = entry.get("draft_root_path")
                if root and Path(root).is_dir():
                    counts[root] = counts.get(root, 0) + 1
            if counts:
                return Path(max(counts, key=counts.get)).resolve()
        except ActionCutError:
            pass
    local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    default = local / "JianyingPro" / "User Data" / "Projects" / "com.lveditor.draft"
    if default.is_dir():
        return default.resolve()
    raise ActionCutError("找不到剪映草稿目录。请设置 JIANYING_DRAFT_ROOT。")


def jianying_env(project_dir: Path, *, draft_root: Path | None = None) -> dict[str, str]:
    env = os.environ.copy()
    vendor = str(VENDOR_SRC)
    env["PYTHONPATH"] = vendor + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["JIANYING_INSTALL_ROOT"] = str(find_jianying_install())
    env["JIANYING_DRAFT_ROOT"] = str((draft_root or find_draft_root()).resolve())
    temp = (Path(project_dir).resolve() / ".tmp" / "jianying").resolve()
    temp.mkdir(parents=True, exist_ok=True)
    env["TEMP"] = str(temp)
    env["TMP"] = str(temp)
    env["TMPDIR"] = str(temp)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _jianying_cli(project_dir: Path, draft_root: Path, args: list[str | Path], *, log_name: str = "jianying_cli.log") -> str:
    if not VENDOR_SRC.is_dir():
        raise ActionCutError(
            f"缺少内置剪映接入组件：{VENDOR_SRC}。请使用完整 ActionCut 发布包，不要单独移动 actioncut 目录。"
        )
    log_path = Path(project_dir).resolve() / "logs" / log_name
    completed = run_process(
        [sys.executable, "-m", "jianying_tool.cli", *args],
        log_path=log_path,
        env=jianying_env(project_dir, draft_root=draft_root),
        timeout=240,
    )
    return log_path.read_text(encoding="utf-8-sig", errors="replace")


def _parse_json_output(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("{"):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass
    raise ActionCutError(f"无法解析剪映工具输出：{text[-1000:]}")


def probe_jianying(project_dir: Path | None = None) -> dict[str, Any]:
    install = find_jianying_install()
    draft_root = find_draft_root()
    result: dict[str, Any] = {
        "ok": False,
        "install_root": str(install),
        "draft_root": str(draft_root),
        "draft_root_exists": draft_root.is_dir(),
        "index_path": str(_index_path()),
        "index_exists": _index_path().is_file(),
        "vendor_src": str(VENDOR_SRC),
        "vendor_present": VENDOR_SRC.is_dir(),
    }
    if not result["vendor_present"]:
        result["error"] = "内置剪映 Python 组件缺失"
        return result
    temp_project = project_dir or Path.cwd()
    try:
        log = _jianying_cli(temp_project, draft_root, ["probe", "--json"], log_name="jianying_probe.log")
        result.update(_parse_json_output(log))
        result["ok"] = bool(result.get("installed_version") and result.get("codec_dir"))
    except Exception as exc:  # pragma: no cover - depends on host install
        result["error"] = str(exc)
    return result


def _jianying_running() -> bool:
    try:
        completed = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq JianyingPro.exe", "/FO", "CSV", "/NH"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=8,
            check=False,
        )
        return b"jianyingpro.exe" in completed.stdout.lower()
    except Exception:
        return False


def _stage_duplicate_basenames(project_dir: Path, index: dict[str, Any], used_sources: set[str]) -> dict[str, Path]:
    names: dict[str, list[str]] = {}
    for sid in used_sources:
        video = next(v for v in index["videos"] if v["video_id"] == sid)
        names.setdefault(Path(video["path"]).name.casefold(), []).append(sid)
    stage_dir = project_dir / ".tmp" / "jianying_stage"
    result: dict[str, Path] = {}
    for sid in used_sources:
        video = next(v for v in index["videos"] if v["video_id"] == sid)
        source = Path(video["path"]).resolve()
        if len(names[source.name.casefold()]) > 1:
            stage_dir.mkdir(parents=True, exist_ok=True)
            target = stage_dir / f"{sid}__{safe_name(source.name, 'source' + source.suffix)}"
            if not target.is_file():
                try:
                    os.link(source, target)
                except OSError:
                    shutil.copy2(source, target)
            result[sid] = target
        else:
            result[sid] = source
    return result


def _verify_native_inspection(project_dir: Path, draft_root: Path, draft_path: Path, edl: dict[str, Any], name: str) -> dict[str, Any]:
    log = _jianying_cli(project_dir, draft_root, ["inspect", str(draft_path)], log_name="jianying_inspect.log")
    inspection = _parse_json_output(log)
    track = next((t for t in inspection.get("tracks", []) if t.get("name") == "main_video"), None)
    if track is None:
        raise ActionCutError("剪映草稿校验失败：找不到 main_video 轨道。")
    native_segments = track.get("segments", [])
    expected = edl["segments"]
    errors: list[str] = []
    if len(native_segments) != len(expected):
        errors.append(f"片段数不一致：剪映草稿 {len(native_segments)}，EDL {len(expected)}")
    for i, (native, e) in enumerate(zip(native_segments, expected)):
        target = native.get("target_timerange") or {}
        source = native.get("source_timerange") or {}
        target_out = target.get("start", 0) / 1_000_000 + target.get("duration", 0) / 1_000_000
        speed = float(native.get("speed") or 0)
        if abs(target.get("start", 0) / 1_000_000 - e["timeline_in"]) > 0.001:
            errors.append(f"片段 {i} 成片起点不一致")
        if abs(target_out - e["timeline_out"]) > 0.003:
            errors.append(f"片段 {i} 成片终点不一致：{target_out:.6f} vs {e['timeline_out']:.6f}")
        if abs(source.get("start", 0) / 1_000_000 - e["source_in"]) > 0.001:
            errors.append(f"片段 {i} 素材起点不一致")
        if abs(source.get("duration", 0) / 1_000_000 - e["source_duration"]) > 0.002:
            errors.append(f"片段 {i} 素材时长不一致")
        if abs(speed - e["speed"]) > 0.001:
            errors.append(f"片段 {i} 倍速不一致：{speed} vs {e['speed']}")
    if not inspection.get("readable"):
        errors.append("剪映工具无法读取生成的草稿")
    if inspection.get("track_count") != 1:
        errors.append(f"预期 1 条视频轨道，实际 {inspection.get('track_count')}")
    if errors:
        raise ActionCutError("剪映草稿生成后校验失败：\n- " + "\n- ".join(errors))
    return inspection


def _native_framing(video: dict[str, Any], segment: dict[str, Any], width: int, height: int) -> tuple[float, float, float]:
    """Translate ActionCut's focal cover-crop into Jianying clip scale/offset.

    Jianying's scale=1 fits the material inside the canvas ("contain").  To
    fill a 9:16 canvas with 16:9 source we multiply by cover/contain.  Offsets
    are expressed in half-canvas units, matching pyJianYingDraft ClipSettings.
    """
    framing = segment.get("framing") or {}
    mode = framing.get("mode", "crop")
    if mode != "crop":
        # Native draft keeps the entire frame (letterboxed fit); the FFmpeg
        # preview/final renderer can additionally blur-pad this segment.
        return 1.0, 0.0, 0.0
    mw = int(video.get("display_width") or video.get("width") or 0)
    mh = int(video.get("display_height") or video.get("height") or 0)
    if mw <= 0 or mh <= 0:
        return 1.0, 0.0, 0.0
    sx, sy = width / mw, height / mh
    cover, contain = max(sx, sy), min(sx, sy)
    scale = cover / contain
    dw, dh = mw * cover, mh * cover
    fx = min(1.0, max(0.0, float(framing.get("focus_x", 0.5))))
    fy = min(1.0, max(0.0, float(framing.get("focus_y", 0.5))))
    tx = (dw - width) * (0.5 - fx) / (width / 2.0)
    ty = (dh - height) * (0.5 - fy) / (height / 2.0)
    return round(scale, 8), round(tx, 8), round(ty, 8)


def register_draft(index_path: Path, draft_path: Path, draft_root: Path, project_dir: Path) -> dict[str, Any]:
    """Insert a compact draft entry into Jianying's home-screen registry.

    The registry lives outside the draft root on Windows.  We back it up inside
    the ActionCut project before changing it, and refuse while Jianying is open
    because the app may overwrite the file from its in-memory list.
    """
    draft_path = draft_path.resolve()
    draft_root = draft_root.resolve()
    if _jianying_running():
        raise ActionCutError("剪映正在运行，不能安全改写草稿索引。请先退出剪映，再执行 --register。")
    if not index_path.is_file():
        raise ActionCutError(f"找不到剪映草稿索引：{index_path}")
    registry = read_json(index_path)
    backup = Path(project_dir).resolve() / "logs" / f"root_meta_info.backup_{stamp()}.json"
    write_json(backup, registry)
    meta_path = draft_path / "draft_meta_info.json"
    meta = read_json(meta_path)
    try:
        content = json.loads((draft_path / "draft_content.json").read_text(encoding="utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ActionCutError("草稿正文已被剪映原生封装，无法直接注册。请在剪映退出时重新生成草稿。") from exc
    store = registry.setdefault("all_draft_store", [])
    template = copy.deepcopy(store[0]) if store else {
        "cloud_draft_cover": False,
        "cloud_draft_sync": False,
        "draft_cloud_last_action_download": False,
        "draft_cloud_purchase_info": "",
        "draft_cloud_template_id": "",
        "draft_cloud_tutorial_info": "",
        "draft_cloud_videocut_purchase_info": "",
        "draft_is_ai_shorts": False,
        "draft_is_cloud_temp_draft": False,
        "draft_is_infinite_canvas_draft": False,
        "draft_is_invisible": False,
        "draft_is_pippit_draft": False,
        "draft_is_web_article_video": False,
        "draft_new_version": "164.0.0",
        "draft_type": "",
        "draft_web_article_video_enter_from": "",
        "pippit_avatar_url": "",
        "pippit_extra_info": "",
        "pippit_id": "",
        "pippit_user_name": "",
        "streaming_edit_draft_ready": True,
        "tm_draft_cloud_completed": "",
        "tm_draft_cloud_entry_id": -1,
        "tm_draft_cloud_modified": 0,
        "tm_draft_cloud_parent_entry_id": -1,
        "tm_draft_cloud_space_id": -1,
        "tm_draft_cloud_user_id": -1,
        "tm_draft_removed": 0,
    }
    now_us = int(time.time() * 1_000_000)
    folder_posix = draft_path.as_posix()
    cover_path = draft_path / "draft_cover.jpg"
    material_size = sum(p.stat().st_size for p in (draft_path / "media").rglob("*") if p.is_file()) if (draft_path / "media").is_dir() else 0
    entry = template
    entry.update(
        {
            "draft_cover": str(cover_path) if cover_path.is_file() else "",
            "draft_fold_path": folder_posix,
            "draft_id": meta.get("draft_id"),
            "draft_json_file": str(draft_path / "draft_content.json"),
            "draft_name": draft_path.name,
            "draft_root_path": folder_posix.rsplit("/", 1)[0],
            "draft_timeline_materials_size": material_size,
            "draft_timeline_materials_size_": material_size,
            "tm_draft_create": int(meta.get("tm_draft_create") or now_us),
            "tm_draft_modified": now_us,
            "tm_duration": int(content.get("duration") or 0),
        }
    )
    # Replace an existing registration for the same folder/id, never duplicate.
    store[:] = [
        item
        for item in store
        if item.get("draft_fold_path") != folder_posix
        and not (meta.get("draft_id") and item.get("draft_id") == meta.get("draft_id") and item.get("draft_name") == draft_path.name)
    ]
    store.insert(0, entry)
    registry["draft_ids"] = len(store)
    temp_path = index_path.with_name(f".{index_path.name}.actioncut.tmp")
    temp_path.write_text(json.dumps(registry, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(temp_path, index_path)
    return {
        "registered": True,
        "index_path": str(index_path),
        "backup": str(backup),
        "draft_id": meta.get("draft_id"),
        "entry_count": len(store),
    }


def build_jianying_draft(
    project_dir: Path,
    *,
    name: str | None = None,
    draft_root: Path | None = None,
    register: bool = False,
    index_path: Path | None = None,
    replace: bool = False,
) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    ensure_project(project_dir)
    edl = read_json(project_dir / "plan" / "edl.json")
    if not edl.get("segments"):
        raise ActionCutError("EDL 没有片段，无法创建剪映草稿。")
    index = load_index(project_dir)
    install = find_jianying_install()
    root = (draft_root or find_draft_root()).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    if _jianying_running():
        raise ActionCutError("剪映正在运行。请先退出剪映，再生成或注册草稿，以免与其内存中的项目索引冲突。")
    title = edl.get("title") or "ActionCut"
    draft_name = safe_name(name or f"AC-{title}-{stamp()}")
    # A draft that is not in the real Jianying root cannot be registered.
    if register and root != find_draft_root().resolve():
        raise ActionCutError("--register 仅适用于真实的剪映草稿目录；请勿对 --draft-root 临时目录注册索引。")
    draft_path = root / draft_name
    if draft_path.exists():
        if not replace:
            raise ActionCutError(f"剪映草稿目录已存在：{draft_path}。请更换 --name，避免覆盖已有工程。")
        # Only replace a draft that this call identifies by exact path below;
        # never recursively remove an arbitrary existing user folder.
        raise ActionCutError("为保护已有工程，ActionCut 不覆盖同名剪映草稿。请换一个 --name。")
    used_sources = {s["source_id"] for s in edl["segments"]}
    staged = _stage_duplicate_basenames(project_dir, index, used_sources)
    video_by_id = {v["video_id"]: v for v in index["videos"]}

    def apply_framing(position: int, segment: dict[str, Any]) -> None:
        scale, tx, ty = _native_framing(video_by_id[segment["source_id"]], segment, 1080, 1920)
        _jianying_cli(
            project_dir,
            root,
            [
                "transform",
                "--root",
                root,
                "--draft",
                draft_name,
                "--track",
                "main_video",
                "--segment",
                str(position),
                "--x",
                f"{tx:.8f}",
                "--y",
                f"{ty:.8f}",
                "--scale",
                f"{scale:.8f}",
            ],
            log_name=f"jianying_framing_{position:02d}.log",
        )

    first = edl["segments"][0]
    _jianying_cli(
        project_dir,
        root,
        [
            "create",
            "--root",
            root,
            "--name",
            draft_name,
            "--video",
            staged[first["source_id"]],
            "--duration",
            f"{first['source_duration']:.6f}",
            "--width",
            "1080",
            "--height",
            "1920",
        ],
        log_name="jianying_create.log",
    )
    # Make the vertical canvas explicit in the native project settings too.
    _jianying_cli(
        project_dir,
        root,
        [
            "project-settings",
            "--root",
            root,
            "--draft",
            draft_name,
            "--width",
            "1080",
            "--height",
            "1920",
            "--ratio",
            "9:16",
            "--fps",
            "30",
        ],
        log_name="jianying_project_settings.log",
    )
    # Configure the first segment exactly from the EDL (source window + speed).
    _jianying_cli(
        project_dir,
        root,
        [
            "edit-segment",
            "--root",
            root,
            "--draft",
            draft_name,
            "--track",
            "main_video",
            "--segment",
            "0",
            "--source-start",
            f"{first['source_in']:.6f}",
            "--source-duration",
            f"{first['source_duration']:.6f}",
            "--target-start",
            "0",
            "--speed",
            f"{first['speed']:.4f}",
            "--no-change-pitch",
        ],
        log_name="jianying_edit_first.log",
    )
    apply_framing(0, first)
    for position, segment in enumerate(edl["segments"][1:], start=1):
        _jianying_cli(
            project_dir,
            root,
            [
                "append-video",
                "--root",
                root,
                "--draft",
                draft_name,
                "--video",
                staged[segment["source_id"]],
                "--track",
                "main_video",
                "--source-start",
                f"{segment['source_in']:.6f}",
                "--source-duration",
                f"{segment['source_duration']:.6f}",
                "--speed",
                f"{segment['speed']:.4f}",
                "--target-start",
                f"{segment['timeline_in']:.6f}",
            ],
            log_name=f"jianying_append_{position:02d}.log",
        )
        apply_framing(position, segment)
    poster = project_dir / "review" / "poster.jpg"
    if poster.is_file():
        _jianying_cli(
            project_dir,
            root,
            ["set-cover", "--root", root, "--draft", draft_name, "--image", poster],
            log_name="jianying_cover.log",
        )
    inspection = _verify_native_inspection(project_dir, root, draft_path, edl, draft_name)
    doctor_log = _jianying_cli(project_dir, root, ["doctor", str(draft_path)], log_name="jianying_doctor.log")
    try:
        doctor = _parse_json_output(doctor_log)
    except ActionCutError:
        doctor = {"ok": False, "raw": doctor_log[-1000:]}
    result: dict[str, Any] = {
        "schema_version": 1,
        "built_at": now_iso(),
        "draft_name": draft_name,
        "draft_path": str(draft_path),
        "draft_root": str(root),
        "install_root": str(install),
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "segment_count": len(inspection.get("tracks", [{}])[0].get("segments", [])) if inspection.get("tracks") else len(edl["segments"]),
        "edl_sha256": sha256_file(project_dir / "plan" / "edl.json"),
        "doctor_ok": doctor.get("ok", None),
        "doctor": doctor,
        "inspect": {
            "track_count": inspection.get("track_count"),
            "track_types": inspection.get("track_types"),
            "tracks": [
                {
                    "name": t.get("name"),
                    "type": t.get("type"),
                    "segments": [
                        {
                            "index": s.get("index"),
                            "target_timerange": s.get("target_timerange"),
                            "source_timerange": s.get("source_timerange"),
                            "speed": s.get("speed"),
                            "material_name": s.get("material_name"),
                        }
                        for s in t.get("segments", [])
                    ],
                }
                for t in inspection.get("tracks", [])
            ],
        },
    }
    if register:
        result["registration"] = register_draft(index_path or _index_path(), draft_path, root, project_dir)
    # Read back the visual transforms that make the native canvas match the
    # review render's vertical focal crop.
    try:
        content_now = json.loads((draft_path / "draft_content.json").read_text(encoding="utf-8-sig"))
        transforms = []
        for native in content_now.get("tracks", [{}])[0].get("segments", []):
            clip = native.get("clip") or {}
            transforms.append(
                {
                    "scale": clip.get("scale"),
                    "transform": clip.get("transform"),
                    "uniform_scale": native.get("uniform_scale"),
                }
            )
        result["framing_transforms"] = transforms
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        result["framing_transforms"] = []
    write_json(project_dir / "plan" / "jianying_project.json", result)
    return result
