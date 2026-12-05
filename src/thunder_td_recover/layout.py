"""分析 .td 临时文件的物理布局。

迅雷下载时先预分配一个与目标等大的 .td 文件，未下载区域在 NTFS 上是
稀疏空洞（读出来全是 0x00），已下载数据按**文件偏移**写入。

因此有两个关键指标：
  * 连续前缀  —— 从 offset 0 起连续有数据的字节数（顺序下载时 = 可看长度）
  * 数据分布  —— 数据段之间是否夹着空洞（BT/P2P 乱序下载的标志）

注意：块大小必须显著小于文件，否则小文件的空洞会被整块吞掉。
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, field

# 扫描粒度。64KB 对绝大多数视频都合适：既能分辨空洞，又不会太慢。
DEFAULT_BLOCK = 64 << 10

# 布局分类
LAYOUT_COMPLETE = "COMPLETE"
LAYOUT_SEQUENTIAL = "SEQUENTIAL"
LAYOUT_SCATTERED = "SCATTERED"
LAYOUT_UNKNOWN = "UNKNOWN"


@dataclass
class LayoutInfo:
    """.td 文件布局的分析结果。"""

    path: str
    logical_size: int
    on_disk_size: int | None = None
    downloaded_bytes: int = 0
    prefix_bytes: int = 0
    longest_run_offset: int = 0
    longest_run_bytes: int = 0
    data_segments: int = 0
    hole_segments: int = 0
    layout: str = LAYOUT_UNKNOWN
    method: str = "zero-hole-scan"
    segments: list[tuple[int, int, bool]] = field(default_factory=list)

    @property
    def sparse(self) -> bool:
        return self.on_disk_size is not None and self.on_disk_size < self.logical_size * 0.98

    @property
    def downloaded_ratio(self) -> float:
        return self.downloaded_bytes / self.logical_size if self.logical_size else 0.0

    @property
    def prefix_ratio(self) -> float:
        return self.prefix_bytes / self.logical_size if self.logical_size else 0.0

    @property
    def is_scattered(self) -> bool:
        """数据是否被空洞分隔成多段（BT/P2P 乱序下载）。"""
        for i, (_, _, has_data) in enumerate(self.segments):
            if not has_data and i + 1 < len(self.segments) and self.segments[i + 1][2]:
                return True
        return False


def scan_segments(path: str, block: int = DEFAULT_BLOCK) -> list[tuple[int, int, bool]]:
    """扫描文件，返回 [(offset, length, has_data)] 合并后的分段。"""
    segs: list[tuple[int, int, bool]] = []
    total = os.path.getsize(path)
    with open(path, "rb") as fh:
        pos = 0
        while pos < total:
            fh.seek(pos)
            buf = fh.read(block)
            if not buf:
                break
            segs.append((pos, len(buf), any(buf)))
            pos += len(buf)

    merged: list[tuple[int, int, bool]] = []
    for off, ln, has in segs:
        if merged and merged[-1][2] == has:
            merged[-1] = (merged[-1][0], merged[-1][1] + ln, has)
        else:
            merged.append((off, ln, has))
    return merged


def refine_boundary(path: str, start: int, before_has_data: bool, block: int = DEFAULT_BLOCK) -> int:
    """二分定位「数据/空洞」分界的精确字节位置。

    扫描是块级的，边界可能落在块中间；用二分把精度提升到字节级。
    """
    size = os.path.getsize(path)
    lo = max(0, start)
    hi = min(size, lo + block)
    with open(path, "rb") as fh:
        while lo < hi:
            mid = (lo + hi) // 2
            fh.seek(mid)
            window = fh.read(4096)
            if not window:
                hi = mid
                continue
            if any(window) == before_has_data:
                lo = mid + 1
            else:
                hi = mid
    return lo


def prefix_length(segments: Sequence[tuple[int, int, bool]], path: str | None = None,
                  block: int = DEFAULT_BLOCK) -> int:
    """从 offset 0 开始的连续已下载长度。

    传入 path 时会对末尾边界做二分细化，把精度从块级提升到字节级。
    """
    length = 0
    for off, ln, has in segments:
        if not has:
            break
        length = off + ln
    if path and length and length < os.path.getsize(path):
        boundary = refine_boundary(path, max(0, length - block), True, block)
        if boundary < length:
            length = boundary
    return length


def longest_data_run(segments: Sequence[tuple[int, int, bool]]) -> tuple[int, int]:
    """找出最长的「连续有数据」区间，返回 (offset, length)。

    乱序下载时数据散布成多块，播放器只能顺序解码，
    所以真正能看的只有最长连续段，而不是总量。
    """
    best = (0, 0)
    cur_off: int | None = None
    cur_len = 0
    for off, ln, has in segments:
        if has:
            if cur_off is None:
                cur_off, cur_len = off, ln
            elif off == cur_off + cur_len:
                cur_len += ln
            else:
                if cur_len > best[1]:
                    best = (cur_off, cur_len)
                cur_off, cur_len = off, ln
        else:
            if cur_off is not None and cur_len > best[1]:
                best = (cur_off, cur_len)
            cur_off, cur_len = None, 0
    if cur_off is not None and cur_len > best[1]:
        best = (cur_off, cur_len)
    return best


def analyze(path: str, block: int = DEFAULT_BLOCK) -> LayoutInfo:
    """分析 .td 文件布局。"""
    logical = os.path.getsize(path)
    segments = scan_segments(path, block)
    downloaded = sum(ln for _, ln, has in segments if has)
    holes = sum(1 for _, _, has in segments if not has)
    data_segs = sum(1 for _, _, has in segments if has)
    prefix = prefix_length(segments, path, block)
    run_off, run_len = longest_data_run(segments)

    info = LayoutInfo(
        path=path,
        logical_size=logical,
        on_disk_size=_on_disk_size(path),
        downloaded_bytes=downloaded,
        prefix_bytes=prefix,
        longest_run_offset=run_off,
        longest_run_bytes=run_len,
        data_segments=data_segs,
        hole_segments=holes,
        segments=list(segments),
    )

    if logical and downloaded >= logical * 0.98 and data_segs <= 1:
        info.layout = LAYOUT_COMPLETE
    elif info.is_scattered:
        info.layout = LAYOUT_SCATTERED
    elif prefix >= logical * 0.9:
        info.layout = LAYOUT_SEQUENTIAL
    else:
        info.layout = LAYOUT_SEQUENTIAL
    return info


def _on_disk_size(path: str) -> int | None:
    """文件实际占用的磁盘字节数（稀疏文件会小于逻辑大小）。"""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    blocks = getattr(stat, "st_blocks", None)
    if blocks is not None:
        return blocks * 512
    return None
