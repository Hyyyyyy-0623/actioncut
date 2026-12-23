from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable


class ActionCutError(RuntimeError):
    """A user-facing ActionCut error."""


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def finite_number(value: Any, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ActionCutError(f"{label} 必须是数字，收到 {value!r}") from exc
    if not math.isfinite(number):
        raise ActionCutError(f"{label} 必须是有限数字")
    return number


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise ActionCutError(f"找不到文件：{path}") from exc
    except json.JSONDecodeError as exc:
        raise ActionCutError(f"JSON 格式错误：{path}：{exc}") from exc


def write_json(path: Path, data: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    # Use a same-directory tempfile so os.replace is atomic.  This also works
    # under Windows sandboxes where TemporaryDirectory's private ACL is denied.
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", newline="\n", delete=False, dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with handle:
            handle.write(text)
        os.replace(handle.name, path)
    finally:
        if os.path.exists(handle.name):
            os.unlink(handle.name)
    return path


def write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def find_ffmpeg() -> Path:
    configured = os.environ.get("ACTIONCUT_FFMPEG")
    candidates: list[Path] = []
    if configured:
        candidates.append(Path(configured).expanduser())
    found = shutil.which("ffmpeg")
    if found:
        candidates.append(Path(found))
    local = Path(__file__).resolve().parent.parent / "bin" / "ffmpeg.exe"
    candidates.append(local)
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise ActionCutError(
        "找不到 ffmpeg。请安装 FFmpeg，或把 ACTIONCUT_FFMPEG 设为 ffmpeg 可执行文件路径。"
    )


def find_ffprobe() -> Path:
    configured = os.environ.get("ACTIONCUT_FFPROBE")
    candidates: list[Path] = []
    if configured:
        candidates.append(Path(configured).expanduser())
    try:
        sibling = find_ffmpeg().with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        candidates.append(sibling)
    except ActionCutError:
        pass
    found = shutil.which("ffprobe")
    if found:
        candidates.append(Path(found))
    local = Path(__file__).resolve().parent.parent / "bin" / "ffprobe.exe"
    candidates.append(local)
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise ActionCutError(
        "找不到 ffprobe。请安装 FFmpeg，或把 ACTIONCUT_FFPROBE 设为 ffprobe 可执行文件路径。"
    )


def run_process(
    command: Iterable[str | Path],
    *,
    log_path: Path | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess:
    args = [str(x) for x in command]
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("wb") as log:
            completed = subprocess.run(
                args,
                stdout=log,
                stderr=subprocess.STDOUT,
                cwd=str(cwd) if cwd else None,
                env=env,
                timeout=timeout,
                check=False,
            )
        if check and completed.returncode != 0:
            tail = log_path.read_bytes()[-5000:].decode("utf-8", errors="replace")
            raise ActionCutError(f"命令执行失败（退出码 {completed.returncode}）：{args[0]}\n{tail}")
        return completed

    completed = subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(cwd) if cwd else None,
        env=env,
        timeout=timeout,
        check=False,
    )
    if check and completed.returncode != 0:
        err = completed.stderr.decode("utf-8", errors="replace")[-5000:]
        out = completed.stdout.decode("utf-8", errors="replace")[-2000:]
        raise ActionCutError(f"命令执行失败（退出码 {completed.returncode}）：{args[0]}\n{err}\n{out}")
    return completed


def ffprobe_json(path: Path) -> dict[str, Any]:
    completed = run_process(
        [
            find_ffprobe(),
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
    )
    try:
        return json.loads(completed.stdout.decode("utf-8-sig", errors="replace"))
    except json.JSONDecodeError as exc:
        raise ActionCutError(f"ffprobe 输出无法解析：{path}") from exc


def parse_fraction(value: Any) -> float | None:
    if value in (None, "", "0/0"):
        return None
    try:
        result = float(Fraction(str(value)))
    except (ValueError, ZeroDivisionError):
        return None
    return result if math.isfinite(result) and result > 0 else None


def timecode(seconds: float, *, compact: bool = False) -> str:
    seconds = max(0.0, float(seconds))
    millis = int(round(seconds * 1000))
    hours, rem = divmod(millis, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, msec = divmod(rem, 1000)
    if compact:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}" if msec == 0 else f"{hours:02d}:{minutes:02d}:{secs:02d}.{msec:03d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{msec:03d}"


def safe_name(text: str, fallback: str = "ActionCut") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip().rstrip(". ")
    return cleaned[:80] or fallback


def ensure_project(project_dir: Path) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    path = project_dir / "project.json"
    if not path.is_file():
        raise ActionCutError(f"不是 ActionCut 项目目录（缺少 project.json）：{project_dir}")
    return read_json(path)


def relative_posix(path: Path, root: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return Path(path).as_posix()

