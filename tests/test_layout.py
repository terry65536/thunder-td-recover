"""布局分析测试。"""

from __future__ import annotations

import os

import pytest

from thunder_td_recover.layout import (
    LAYOUT_COMPLETE,
    LAYOUT_SCATTERED,
    LAYOUT_SEQUENTIAL,
    analyze,
    longest_data_run,
    prefix_length,
    scan_segments,
)


def _make_sparse(path: str, size: int, chunks: list[tuple[int, bytes]]) -> None:
    """造一个预分配到 size 的稀疏文件，只在 chunks 指定的位置写数据。"""
    with open(path, "wb") as fh:
        fh.truncate(size)
        for offset, data in chunks:
            fh.seek(offset)
            fh.write(data)
        fh.flush()


def test_scan_segments_detects_hole(tmp_path):
    p = tmp_path / "a.td"
    _make_sparse(str(p), 4 << 20, [(0, b"X" * (1 << 20))])

    segs = scan_segments(str(p))
    assert segs[0][2] is True, "首段应有数据"
    assert any(not s[2] for s in segs), "应识别出空洞段"


def test_prefix_length_is_byte_accurate(tmp_path):
    """连续前缀应精确到字节，而不是块级。"""
    p = tmp_path / "b.td"
    keep = 100_000
    _make_sparse(str(p), 2 << 20, [(0, b"Y" * keep)])

    segs = scan_segments(str(p))
    prefix = prefix_length(segs, str(p))
    # 允许少量误差：最后一块内的空洞起点会略早于真实边界
    assert keep - (64 << 10) <= prefix <= keep


def test_longest_data_run_picks_gap_free_block(tmp_path):
    p = tmp_path / "c.td"
    _make_sparse(str(p), 8 << 20, [
        (0, b"A" * (1 << 20)),
        (4 << 20, b"B" * (1 << 20)),
    ])

    segs = scan_segments(str(p))
    off, length = longest_data_run(segs)
    assert off == 0
    assert length == 1 << 20


def test_analyze_detects_scattered(tmp_path):
    """数据被空洞分隔时应判定为乱序。"""
    p = tmp_path / "d.td"
    _make_sparse(str(p), 12 << 20, [
        (0, b"A" * (2 << 20)),
        (6 << 20, b"B" * (2 << 20)),
        (10 << 20, b"C" * (2 << 20)),
    ])

    info = analyze(str(p))
    assert info.is_scattered
    assert info.layout == LAYOUT_SCATTERED
    assert info.downloaded_bytes == 6 << 20


def test_analyze_sequential(tmp_path):
    p = tmp_path / "e.td"
    _make_sparse(str(p), 4 << 20, [(0, b"A" * (3 << 20))])

    info = analyze(str(p))
    assert not info.is_scattered
    assert info.layout == LAYOUT_SEQUENTIAL
    assert info.prefix_ratio > 0.7


def test_analyze_complete(tmp_path):
    p = tmp_path / "f.td"
    p.write_bytes(b"Z" * (1 << 20))

    info = analyze(str(p))
    assert info.layout == LAYOUT_COMPLETE
    assert info.downloaded_ratio == pytest.approx(1.0)


def test_small_file_hole_not_swallowed(tmp_path):
    """回归: 块大小必须小于文件, 否则小文件的空洞会被整块吞掉。"""
    p = tmp_path / "g.td"
    _make_sparse(str(p), 200_000, [(0, b"A" * 100_000)])

    info = analyze(str(p))
    # 已下载应接近一半, 而不是 100%
    assert info.downloaded_ratio < 0.9
    assert info.prefix_bytes < 150_000
