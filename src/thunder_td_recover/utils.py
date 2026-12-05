"""通用工具函数。"""

from __future__ import annotations

import shutil
import subprocess
from typing import Sequence

_UNITS = ("B", "KB", "MB", "GB", "TB", "PB")


def human_bytes(n: float) -> str:
    """把字节数格式化成人类可读形式。"""
    n = float(n)
    for u in _UNITS:
        if n < 1024:
            return f"{n:.2f} {u}"
        n /= 1024
    return f"{n:.2f} PB"


def run(cmd: Sequence[str], timeout: float | None = None) -> tuple[int, str]:
    """执行命令并返回 (returncode, 合并的 stdout+stderr)。"""
    try:
        proc = subprocess.run(list(cmd), capture_output=True, timeout=timeout)
    except FileNotFoundError:
        return 127, f"命令不存在: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "命令超时"
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    return proc.returncode, out + err


def which(prog: str) -> str | None:
    return shutil.which(prog)


def have_ffmpeg() -> bool:
    return bool(which("ffmpeg") or which("ffmpeg.exe"))


def have_ffprobe() -> bool:
    return bool(which("ffprobe") or which("ffprobe.exe"))
