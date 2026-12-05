"""容器格式识别与 MP4 box 解析。"""

from __future__ import annotations

import struct
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

# 容器类型标识
FMT_MP4 = "mp4"
FMT_MKV = "mkv"
FMT_TS = "ts"
FMT_FLV = "flv"
FMT_ASF = "asf"
FMT_RMVB = "rmvb"

# MP4 顶层容器 box（这些 box 内部还有子 box，需要递归解析）
CONTAINER_BOXES = frozenset({
    "moov", "trak", "mdia", "minf", "stbl", "edts", "dinf",
    "udta", "mvex", "moof", "traf",
})

# 递归深度需覆盖 moov > trak > mdia > minf > stbl > stsd
MAX_BOX_DEPTH = 8


@dataclass
class ContainerInfo:
    """识别出的容器格式信息。"""

    formats: list[str] = field(default_factory=list)
    offsets: dict[str, int] = field(default_factory=dict)

    @property
    def primary(self) -> str | None:
        """最主要的容器类型（按优先级）。"""
        for fmt in (FMT_MP4, FMT_MKV, FMT_TS, FMT_FLV, FMT_ASF, FMT_RMVB):
            if fmt in self.formats:
                return fmt
        return self.formats[0] if self.formats else None


def detect_container(path: str, segments: Sequence[tuple[int, int, bool]] | None = None) -> ContainerInfo:
    """在文件已下载数据里嗅探容器类型。

    只扫描有数据的区段——空洞里全是 0，不可能命中签名。
    """
    import os

    if segments is None:
        segments = [(0, os.path.getsize(path), True)]

    hits: dict[str, int] = {}
    chunk_size = 4 << 20
    with open(path, "rb") as fh:
        for off, ln, has_data in segments:
            if not has_data:
                continue
            pos, end, scanned = off, off + ln, 0
            while pos < end and scanned < chunk_size:
                fh.seek(pos)
                buf = fh.read(min(chunk_size, end - pos))
                if not buf:
                    break
                scanned += len(buf)

                if FMT_MP4 not in hits:
                    i = buf.find(b"ftyp")
                    if i >= 0:
                        hits[FMT_MP4] = pos + i
                if FMT_MKV not in hits:
                    i = buf.find(b"\x1a\x45\xdf\xa3")
                    if i >= 0:
                        hits[FMT_MKV] = pos + i
                if FMT_FLV not in hits:
                    i = buf.find(b"FLV\x01")
                    if i >= 0:
                        hits[FMT_FLV] = pos + i
                if FMT_ASF not in hits:
                    i = buf.find(b"\x30\x26\xb2\x75\x8e\x66\xcf\x11")
                    if i >= 0:
                        hits[FMT_ASF] = pos + i
                if FMT_RMVB not in hits:
                    i = buf.find(b".RMF")
                    if i >= 0:
                        hits[FMT_RMVB] = pos + i
                if FMT_TS not in hits:
                    ts_off = _find_ts_sync(buf)
                    if ts_off is not None:
                        hits[FMT_TS] = pos + ts_off

                if len(hits) >= 5:
                    break
                pos += len(buf)

    return ContainerInfo(formats=list(hits.keys()), offsets=hits)


def _find_ts_sync(buf: bytes) -> int | None:
    """找 MPEG-TS 同步字节。

    必须连续多个 188 字节包都是 0x47 才算，否则会把 H.264 负载里的
    0x47 误判成 TS。
    """
    for i in range(0, max(0, len(buf) - 188 * 8), 188):
        if buf[i] != 0x47:
            continue
        hits = sum(1 for k in range(8) if buf[i + k * 188] == 0x47)
        if hits >= 6:
            return i
    return None


# ------------------------------------------------------------- MP4 box


def parse_mp4_boxes(path: str, start: int = 0, end: int | None = None,
                    depth: int = 0, max_depth: int = MAX_BOX_DEPTH) -> list[dict[str, Any]]:
    """递归解析 MP4 box 树。

    返回的每个节点形如::

        {"type": "moov", "off": 32, "size": 459, "start": 40, "end": 491, "children": [...]}
    """
    import os

    if end is None:
        end = os.path.getsize(path)

    boxes: list[dict[str, Any]] = []
    with open(path, "rb") as fh:
        pos = start
        while pos + 8 <= end:
            fh.seek(pos)
            hdr = fh.read(8)
            if len(hdr) < 8:
                break
            size = struct.unpack(">I", hdr[0:4])[0]
            btype = hdr[4:8].decode("latin1", "replace")
            header = 8
            if size == 1:  # 64-bit largesize
                ext = fh.read(8)
                if len(ext) < 8:
                    break
                size = struct.unpack(">Q", ext)[0]
                header = 16
            elif size == 0:
                size = end - pos
            if size < header:
                break
            # 预分配空洞会产生伪 box（类型不是合法 4 字符），跳过
            if not all(32 <= ord(c) < 127 for c in btype):
                break

            node: dict[str, Any] = {
                "type": btype, "off": pos, "size": size,
                "start": pos + header, "end": pos + size,
            }
            if btype in CONTAINER_BOXES and depth < max_depth:
                node["children"] = parse_mp4_boxes(path, pos + header, pos + size,
                                                   depth + 1, max_depth)
            boxes.append(node)
            pos += size
    return boxes


def iter_boxes(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """深度遍历 box 树。"""
    yield node
    for child in node.get("children", []):
        yield from iter_boxes(child)


def find_box(boxes: Sequence[dict[str, Any]], btype: str) -> dict[str, Any] | None:
    """在 box 树里查找指定类型的第一个 box。"""
    for b in boxes:
        if b["type"] == btype:
            return b
        children = b.get("children")
        if children:
            found = find_box(children, btype)
            if found:
                return found
    return None


def count_stsd_entries(moov: dict[str, Any], path: str) -> int | None:
    """统计 moov 里 stsd 的实际条目数。

    0 表示索引是空壳（退化/损坏），None 表示根本没找到 stsd。
    """
    total = 0
    found = False
    with open(path, "rb") as fh:
        for trak in moov.get("children", []):
            if trak["type"] != "trak":
                continue
            for b in iter_boxes(trak):
                if b["type"] != "stsd":
                    continue
                found = True
                # stsd payload: [4B version+flags][4B entry_count]
                fh.seek(b["start"])
                payload = fh.read(8)
                if len(payload) >= 8:
                    total += struct.unpack(">I", payload[4:8])[0]
    return total if found else None


@dataclass
class Mp4Info:
    """MP4 结构信息。"""

    boxes: list[dict[str, Any]] = field(default_factory=list)
    moov: dict[str, Any] | None = None
    mdat: dict[str, Any] | None = None
    faststart: bool | None = None
    stsd_entries: int | None = None

    @property
    def has_index(self) -> bool:
        return self.moov is not None

    @property
    def empty_index(self) -> bool:
        """有 moov 但轨道样本表是空的（退化/损坏）。"""
        return self.stsd_entries == 0

    @property
    def top_level_types(self) -> list[str]:
        return [b["type"] for b in self.boxes]


def probe_mp4(path: str) -> Mp4Info:
    """解析 MP4 结构。"""
    info = Mp4Info()
    try:
        boxes = parse_mp4_boxes(path)
    except (OSError, struct.error):
        return info
    info.boxes = boxes
    moov = find_box(boxes, "moov")
    mdat = find_box(boxes, "mdat")
    info.moov = moov
    info.mdat = mdat
    if moov and mdat:
        info.faststart = moov["off"] < mdat["off"]
    if moov:
        try:
            info.stsd_entries = count_stsd_entries(moov, path)
        except (OSError, struct.error):
            pass
    return info
