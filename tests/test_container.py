"""容器识别与 MP4 box 解析测试。"""

from __future__ import annotations

import struct

from thunder_td_recover.container import (
    FMT_MKV,
    FMT_MP4,
    FMT_TS,
    count_stsd_entries,
    detect_container,
    find_box,
    parse_mp4_boxes,
    probe_mp4,
)


def _box(btype: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I", 8 + len(payload)) + btype + payload


def _full_box(btype: bytes, version_flags: int, payload: bytes = b"") -> bytes:
    return _box(btype, struct.pack(">I", version_flags) + payload)


def _minimal_mp4(stsd_entries: int = 1) -> bytes:
    """构造一个结构完整但极简的 MP4。"""
    ftyp = _box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso2avc1mp41")
    mvhd = _full_box(b"mvhd", 0, b"\x00" * 100)
    tkhd = _full_box(b"tkhd", 0x000007, b"\x00" * 84)
    mdhd = _full_box(b"mdhd", 0, b"\x00" * 24)
    hdlr = _full_box(b"hdlr", 0, b"\x00" * 24)
    vmhd = _full_box(b"vmhd", 1, b"\x00" * 8)
    url = _full_box(b"url ", 1)
    dref = _full_box(b"dref", 0, struct.pack(">I", 1) + url)
    dinf = _box(b"dinf", dref)
    stsd = _full_box(b"stsd", 0, struct.pack(">I", stsd_entries) + b"\x00" * 8)
    stts = _full_box(b"stts", 0, struct.pack(">I", 0))
    stsc = _full_box(b"stsc", 0, struct.pack(">I", 0))
    stsz = _full_box(b"stsz", 0, struct.pack(">II", 0, 0))
    stco = _full_box(b"stco", 0, struct.pack(">I", 0))
    stbl = _box(b"stbl", stsd + stts + stsc + stsz + stco)
    minf = _box(b"minf", vmhd + dinf + stbl)
    mdia = _box(b"mdia", mdhd + hdlr + minf)
    trak = _box(b"trak", tkhd + mdia)
    moov = _box(b"moov", mvhd + trak)
    mdat = _box(b"mdat", b"\x00" * 1024)
    return ftyp + moov + mdat


def test_parse_boxes_finds_top_level(tmp_path):
    p = tmp_path / "x.mp4"
    p.write_bytes(_minimal_mp4())

    boxes = parse_mp4_boxes(str(p))
    types = [b["type"] for b in boxes]
    assert types == ["ftyp", "moov", "mdat"]


def test_find_box_recursive(tmp_path):
    p = tmp_path / "y.mp4"
    p.write_bytes(_minimal_mp4())

    boxes = parse_mp4_boxes(str(p))
    assert find_box(boxes, "stsd") is not None
    assert find_box(boxes, "stco") is not None
    assert find_box(boxes, "nonexistent") is None


def test_probe_mp4_faststart(tmp_path):
    p = tmp_path / "z.mp4"
    p.write_bytes(_minimal_mp4())

    info = probe_mp4(str(p))
    assert info.has_index
    assert info.faststart is True
    assert info.empty_index is False
    assert info.stsd_entries == 1


def test_probe_mp4_detects_empty_index(tmp_path):
    """回归: 递归深度要够, 否则找不到 stsd, 空索引会漏检。"""
    p = tmp_path / "empty.mp4"
    p.write_bytes(_minimal_mp4(stsd_entries=0))

    info = probe_mp4(str(p))
    assert info.has_index
    assert info.empty_index is True


def test_count_stsd_entries(tmp_path):
    p = tmp_path / "c.mp4"
    p.write_bytes(_minimal_mp4(stsd_entries=3))

    boxes = parse_mp4_boxes(str(p))
    moov = find_box(boxes, "moov")
    assert count_stsd_entries(moov, str(p)) == 3


def test_detect_container_mp4(tmp_path):
    p = tmp_path / "d.mp4"
    p.write_bytes(_minimal_mp4())

    info = detect_container(str(p))
    assert FMT_MP4 in info.formats
    assert info.primary == FMT_MP4


def test_detect_container_mkv(tmp_path):
    p = tmp_path / "e.mkv"
    p.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 4096)

    info = detect_container(str(p))
    assert FMT_MKV in info.formats


def test_detect_container_ts_requires_consecutive_sync(tmp_path):
    """回归: 单个 0x47 不算 TS, 会误判 H.264 负载。"""
    # 伪造 188 字节包但只有首字节是 0x47 -> 不应判为 TS
    payload = bytearray(b"\x47" + b"\x00" * 187)
    payload += b"\xAA" * 4096
    p = tmp_path / "f.bin"
    p.write_bytes(bytes(payload))

    info = detect_container(str(p))
    assert FMT_TS not in info.formats
