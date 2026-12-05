"""通用工具函数。"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence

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


def _imageio_ffmpeg() -> str | None:
    """探测 imageio-ffmpeg 包自带的 ffmpeg 二进制。

    imageio-ffmpeg 通过 PyPI 分发自带 ffmpeg，跨平台可用，
    在没有系统 ffmpeg 的环境（如 CI runner）里是可靠的兜底。
    """
    try:
        import imageio_ffmpeg
    except Exception:
        return None
    try:
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None
    return exe if exe and os.path.exists(exe) else None


def find_ffmpeg() -> str | None:
    """返回可用的 ffmpeg 路径：优先系统 PATH，其次 imageio-ffmpeg。"""
    for name in ("ffmpeg", "ffmpeg.exe"):
        found = shutil.which(name)
        if found:
            return found
    return _imageio_ffmpeg()


def have_ffmpeg() -> bool:
    return find_ffmpeg() is not None


def have_ffprobe() -> bool:
    return bool(shutil.which("ffprobe") or shutil.which("ffprobe.exe"))
