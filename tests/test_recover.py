"""恢复策略与 CLI 测试。

依赖 ffmpeg 的用例在没有 ffmpeg 时自动跳过。
"""

from __future__ import annotations

import os
import struct
import subprocess

import pytest

from thunder_td_recover.cli import main
from thunder_td_recover.container import detect_container
from thunder_td_recover.layout import analyze
from thunder_td_recover.recover import (
    RecoveryStrategy,
    choose_strategy,
    default_output_name,
    recover,
)
from thunder_td_recover.utils import find_ffmpeg, have_ffmpeg


def _ffmpeg_exe() -> str:
    """测试里生成样本用的 ffmpeg 路径（系统优先, 否则 imageio-ffmpeg 自带）。"""
    exe = find_ffmpeg()
    assert exe, "需要可用的 ffmpeg"
    return exe


def _box(btype: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I", 8 + len(payload)) + btype + payload


def _minimal_mp4(stsd_entries: int = 1) -> bytes:
    ftyp = _box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso2avc1mp41")
    mvhd = _box(b"mvhd", struct.pack(">I", 0) + b"\x00" * 100)
    tkhd = _box(b"tkhd", struct.pack(">I", 0x000007) + b"\x00" * 84)
    mdhd = _box(b"mdhd", struct.pack(">I", 0) + b"\x00" * 24)
    hdlr = _box(b"hdlr", struct.pack(">I", 0) + b"\x00" * 24)
    vmhd = _box(b"vmhd", struct.pack(">I", 1) + b"\x00" * 8)
    url = _box(b"url ", struct.pack(">I", 1))
    dref = _box(b"dref", struct.pack(">I", 0) + struct.pack(">I", 1) + url)
    dinf = _box(b"dinf", dref)
    stsd = _box(b"stsd", struct.pack(">I", 0) + struct.pack(">I", stsd_entries) + b"\x00" * 8)
    stbl = _box(b"stbl", stsd + _box(b"stts", struct.pack(">II", 0, 0)) +
                _box(b"stsc", struct.pack(">II", 0, 0)) +
                _box(b"stsz", struct.pack(">III", 0, 0, 0)) +
                _box(b"stco", struct.pack(">II", 0, 0)))
    minf = _box(b"minf", vmhd + dinf + stbl)
    mdia = _box(b"mdia", mdhd + hdlr + minf)
    trak = _box(b"trak", tkhd + mdia)
    moov = _box(b"moov", mvhd + trak)
    return ftyp + moov + _box(b"mdat", b"\x00" * 2048)


def _make_td(src: str, dst: str, ratio: float) -> None:
    total = os.path.getsize(src)
    keep = int(total * ratio)
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        fout.write(fin.read(keep))
        fout.truncate(total)
        fout.flush()


# ------------------------------------------------------------ 策略选择


def test_choose_strategy_faststart(tmp_path):
    p = tmp_path / "a.mp4"
    p.write_bytes(_minimal_mp4())

    layout = analyze(str(p))
    container = detect_container(str(p), layout.segments)
    strategy, _ = choose_strategy(layout, container)
    assert strategy == RecoveryStrategy.FFMPEG


def test_choose_strategy_empty_index_uses_raw(tmp_path):
    """空索引应转 raw, 而不是硬撑 ffmpeg。"""
    p = tmp_path / "b.mp4"
    p.write_bytes(_minimal_mp4(stsd_entries=0))

    layout = analyze(str(p))
    container = detect_container(str(p), layout.segments)
    strategy, _ = choose_strategy(layout, container)
    assert strategy == RecoveryStrategy.RAW


def test_default_output_name():
    assert default_output_name("D:/x/movie.mp4.td") == "movie.mp4_partial.mp4"
    assert default_output_name("D:/x/movie.mp4.bt.td") == "movie.mp4_partial.mp4"
    assert default_output_name("D:/x/movie.mp4.!ut") == "movie.mp4_partial.mp4"


def test_default_output_name_xltd():
    """迅雷 9 用 .xltd 后缀, 必须能识别。"""
    assert default_output_name("D:/x/movie.mp4.xltd") == "movie.mp4_partial.mp4"
    assert default_output_name("/tmp/电影.mkv.xltd") == "电影.mkv_partial.mp4"


# ------------------------------------------------------------ CLI 冒烟


def test_cli_doctor(capsys):
    assert main(["doctor"]) == 0
    assert "Python" in capsys.readouterr().out


def test_cli_probe_json(tmp_path, capsys):
    p = tmp_path / "c.mp4"
    p.write_bytes(_minimal_mp4())

    assert main(["probe", str(p), "--json"]) == 0
    out = capsys.readouterr().out
    assert '"logical_size"' in out
    assert '"suggested_strategy"' in out


def test_cli_probe_missing_file(capsys):
    assert main(["probe", "/nonexistent/file.td"]) == 1


def test_cli_help(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "tdrecover" in capsys.readouterr().out


# ------------------------------------------------- 需要 ffmpeg 的用例


@pytest.mark.skipif(not have_ffmpeg(), reason="需要 ffmpeg")
def test_recover_faststart_produces_playable(tmp_path):
    src = tmp_path / "full.mp4"
    subprocess.run(
        [_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=10",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-movflags", "+faststart", "-y", str(src)],
        check=True, capture_output=True,
    )
    td = tmp_path / "movie.mp4.td"
    _make_td(str(src), str(td), 0.6)

    out = tmp_path / "out.mp4"
    result = recover(str(td), out=str(out))
    assert result.ok, result.message
    assert out.exists()
    assert out.stat().st_size > 0
    # 60% 下载 -> 时长应明显小于原始 10s
    assert result.real_duration is not None
    assert result.real_duration < 9.5


@pytest.mark.skipif(not have_ffmpeg(), reason="需要 ffmpeg")
def test_recover_scattered_keeps_timeline(tmp_path):
    src = tmp_path / "full.mp4"
    subprocess.run(
        [_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=size=640x480:rate=25:duration=20",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-movflags", "+faststart", "-y", str(src)],
        check=True, capture_output=True,
    )
    total = os.path.getsize(src)
    chunk = 64 << 10
    # 至少要能分出 4 块, 否则形成不了"数据-空洞-数据"的离散分布
    assert total > chunk * 4, "样本需要足够大才能形成多块离散分布"

    td = tmp_path / "bt.mp4.td"
    with open(src, "rb") as fin, open(td, "wb") as fout:
        fout.truncate(total)
        for i in range(0, total, chunk * 4):   # 隔三块下一块 -> 块间有空洞
            fin.seek(i)
            fout.seek(i)
            fout.write(fin.read(chunk))
        fout.flush()

    layout = analyze(str(td))
    assert layout.is_scattered, "应识别为乱序布局"

    out = tmp_path / "out_bt.mp4"
    result = recover(str(td), out=str(out))
    assert result.ok, result.message
    assert result.strategy == RecoveryStrategy.SCATTERED
