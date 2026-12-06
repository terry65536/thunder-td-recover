"""补全策略：把 .td 的已下载部分变成可播放的普通文件。"""

from __future__ import annotations

import os
import re
import shutil
import struct
from dataclasses import dataclass
from enum import Enum
from typing import Callable

from .container import (
    FMT_MKV,
    FMT_MP4,
    FMT_TS,
    ContainerInfo,
    detect_container,
    find_box,
    parse_mp4_boxes,
    probe_mp4,
)
from .layout import LAYOUT_SCATTERED, LayoutInfo
from .utils import find_ffmpeg, have_ffmpeg, human_bytes, run


class RecoveryStrategy(str, Enum):
    """可用的补全策略。"""

    FFMPEG = "ffmpeg"
    MOOV_INJECT = "moov-inject"
    SCATTERED = "scattered"
    UNTRUNC = "untrunc"
    RAW = "raw"


@dataclass
class RecoverResult:
    """一次补全的结果。"""

    ok: bool
    output: str | None
    strategy: RecoveryStrategy | None = None
    message: str = ""
    real_duration: float | None = None
    reason: str = ""
    """选择该策略的原因（用于展示给用户）。"""

    @property
    def size(self) -> int:
        if self.output and os.path.exists(self.output):
            return os.path.getsize(self.output)
        return 0


# --------------------------------------------------------------- 工具


def _ffmpeg() -> str:
    """返回 ffmpeg 可执行文件路径（优先系统 PATH，其次 imageio-ffmpeg 自带）。"""
    exe = find_ffmpeg()
    if not exe:
        return "ffmpeg"   # 交给 run() 报"命令不存在"
    return exe



def probe_real_duration(path: str) -> float | None:
    """探测实际可解码的时长（而非容器声明的时长）。

    容器 moov 声明的是完整时长，但尾部是未下载的空洞，只有真正解码
    成功的那部分才算数。做法是全量解码到 null，读 ffmpeg 的 time= 汇总。

    注意不能用 -v error，那会连 stats 汇总行一起抑制掉。
    """
    if not have_ffmpeg():
        return None
    rc, log = run([
        _ffmpeg(), "-hide_banner", "-nostats",
        "-i", path, "-map", "0:v:0", "-f", "null", "-",
    ], timeout=3600)
    matches = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", log)
    if not matches:
        return None
    h, m, s = matches[-1]
    return int(h) * 3600 + int(m) * 60 + float(s)


def _trim_to_range(src: str, dst: str, start: int, end: int) -> None:
    """把 src 的 [start, end) 区段拷到 dst。"""
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        fin.seek(start)
        remaining = end - start
        while remaining > 0:
            chunk = fin.read(min(1 << 20, remaining))
            if not chunk:
                break
            fout.write(chunk)
            remaining -= len(chunk)


def _patch_stco(moov_bytes: bytearray, delta: int) -> int:
    """在 moov 里找到 stco/co64，把每个 chunk offset 加上 delta。

    stco = 32 位偏移，co64 = 64 位，表结构都是::

        [4B version+flags][4B entry_count][entry_count * N offsets]
    """
    patched = 0
    for btype, esize in ((b"stco", 4), (b"co64", 8)):
        pos = 0
        while True:
            i = moov_bytes.find(btype, pos)
            if i < 0:
                break
            base = i + 4
            if base + 8 > len(moov_bytes):
                break
            count = struct.unpack(">I", moov_bytes[base + 4:base + 8])[0]
            table = base + 8
            if count > 10_000_000 or table + count * esize > len(moov_bytes):
                pos = i + 4
                continue
            for k in range(count):
                off = table + k * esize
                cur = struct.unpack(">I" if esize == 4 else ">Q", moov_bytes[off:off + esize])[0]
                new = cur + delta
                moov_bytes[off:off + esize] = struct.pack(
                    ">I" if esize == 4 else ">Q",
                    new & 0xFFFFFFFF if esize == 4 else new)
                patched += 1
            pos = table + count * esize
    return patched


# ------------------------------------------------------------- 策略实现


def strategy_ffmpeg(src: str, out: str, start: int, end: int) -> tuple[bool, str]:
    """索引在前 / 流式容器：ffmpeg 容错转封装。

    关键参数：
      -err_detect ignore_err      忽略读取错误
      +discardcorrupt             丢掉损坏帧而不是整个解码失败
      -c copy                     只重封装不重编码，画质完全无损
    """
    if not have_ffmpeg():
        return False, "ffmpeg 未安装"

    logical = os.path.getsize(src)
    src_in = src
    tmp_trim: str | None = None
    if end and end < logical:
        # 只取部分内容时先裁出独立文件，避免把尾部空洞也当零字节拷进去
        tmp_trim = out + ".trim.mp4"
        _trim_to_range(src, tmp_trim, start, end)
        src_in = tmp_trim
        start, end = 0, None

    cmd = [
        _ffmpeg(), "-hide_banner", "-loglevel", "warning",
        "-err_detect", "ignore_err",
        "-fflags", "+genpts+discardcorrupt",
    ]
    if start:
        cmd += ["-ss", str(start)]
    cmd += ["-i", src_in]
    if end:
        cmd += ["-t", str(end - start)]
    cmd += ["-c", "copy", "-f", "mp4", "-movflags", "+faststart", "-y", out]

    rc, log = run(cmd, timeout=3600)
    ok = rc == 0 and os.path.exists(out) and os.path.getsize(out) > 0
    if tmp_trim and os.path.exists(tmp_trim):
        os.remove(tmp_trim)

    if ok:
        _trim_to_real_duration(out, log)
    return ok, log


def strategy_scattered(src: str, out: str, start: int, end: int) -> tuple[bool, str]:
    """BT / P2P 乱序分块：整文件容错转封装。

    关键洞察：乱序下载时 moov 索引仍完整描述了每个样本的原始偏移，
    ffmpeg 能按索引跳着读，遇到空洞（全是 0）时报错并跳过，最终把已下载
    的片段首尾相接成连续可播文件。

    对比按字节裁剪：那会破坏时间轴连续性。本策略保留原始时间戳，
    缺失处表现为损坏帧跳过，画面与声音仍同步。
    """
    if not have_ffmpeg():
        return False, "ffmpeg 未安装"
    rc, log = run([
        _ffmpeg(), "-hide_banner", "-loglevel", "warning",
        "-err_detect", "ignore_err",
        "-fflags", "+genpts+discardcorrupt",
        "-i", src, "-c", "copy", "-f", "mp4", "-movflags", "+faststart", "-y", out,
    ], timeout=3600)
    ok = rc == 0 and os.path.exists(out) and os.path.getsize(out) > 0
    if ok:
        _trim_to_real_duration(out, log)
    return ok, log


def strategy_moov_inject(src: str, out: str, start: int, end: int,
                         reference: str | None) -> tuple[bool, str]:
    """索引在尾部或缺失：注入参考文件的 moov。

    原理：
      .td 预分配到最终大小，数据按文件偏移写入，所以 .td 与完整文件是
      同一套偏移坐标系。缺的只是索引 moov。把参考文件的 moov 拿过来，
      并按 ``delta = target_mdat_start - reference_mdat_start`` 重写
      moov 里的 stco/co64 样本偏移，索引就与 .td 完全对齐。

    相比 untrunc：不需要外部工具，不猜 NAL 边界，画质完全无损。
    """
    if not reference:
        return False, "缺少参考文件（--reference）"
    if not os.path.exists(reference):
        return False, f"参考文件不存在: {reference}"

    rboxes = parse_mp4_boxes(reference)
    rmoov = find_box(rboxes, "moov")
    rmdat = find_box(rboxes, "mdat")
    if not rmoov:
        return False, "参考文件里没有 moov（参考文件本身不完整？）"
    if not rmdat:
        return False, "参考文件里没有 mdat"

    with open(reference, "rb") as fh:
        fh.seek(rmoov["off"])
        moov_bytes = bytearray(fh.read(rmoov["size"]))

    tboxes = parse_mp4_boxes(src)
    tmdat = find_box(tboxes, "mdat")
    if not tmdat:
        return False, "目标 .td 里找不到 mdat"
    delta = tmdat["start"] - rmdat["start"]

    n = _patch_stco(moov_bytes, delta)
    if n == 0:
        return False, "参考 moov 里没找到 stco/co64，无法对齐偏移"

    total = os.path.getsize(src)
    new_moov_off = total - len(moov_bytes)
    if new_moov_off < 0:
        return False, "参考文件比 .td 还大，无法对齐"

    tmp = out + ".inj.mp4"
    with open(src, "rb") as fin, open(tmp, "wb") as fout:
        remaining = new_moov_off
        while remaining > 0:
            chunk = fin.read(min(1 << 20, remaining))
            if not chunk:
                break
            fout.write(chunk)
            remaining -= len(chunk)
        fout.seek(new_moov_off)
        fout.write(bytes(moov_bytes))
        fout.truncate(total)
        fout.flush()

    if not have_ffmpeg():
        shutil.move(tmp, out)
        return True, f"ffmpeg 不可用，已输出注入索引的中间文件（用 VLC 播放）。已重定位 {n} 个 chunk 偏移"

    rc, log = run([
        _ffmpeg(), "-hide_banner", "-loglevel", "warning",
        "-err_detect", "ignore_err", "-fflags", "+genpts+discardcorrupt",
        "-i", tmp, "-c", "copy", "-movflags", "+faststart", "-y", out,
    ], timeout=3600)
    ok = rc == 0 and os.path.exists(out) and os.path.getsize(out) > 0

    if ok:
        _trim_to_real_duration(out, log)
    else:
        shutil.move(tmp, out)
        return True, f"ffmpeg 失败，已输出注入索引的中间文件（用 VLC 播放）。{log[-300:]}"
    if os.path.exists(tmp):
        os.remove(tmp)
    return True, f"已重定位 {n} 个 chunk 偏移（delta={delta}）。{log[-300:]}"


def strategy_untrunc(src: str, out: str, start: int, end: int,
                     reference: str | None) -> tuple[bool, str]:
    """兜底：用 untrunc + 参考文件重建 moov。"""
    if not reference:
        return False, "缺少参考文件（--reference）"
    exe = shutil.which("untrunc") or shutil.which("untrunc.exe")
    if not exe:
        return False, "untrunc 未安装（https://github.com/anthwlock/untrunc）"
    rc, log = run([exe, reference, src], timeout=3600)
    fixed = src + "_fixed.mp4"
    if rc == 0 and os.path.exists(fixed):
        shutil.move(fixed, out)
        return True, "untrunc 重建成功"
    return False, log[-2000:]


def strategy_raw(src: str, out: str, start: int, end: int) -> tuple[bool, str]:
    """索引是空壳 / 容器不可用：暴力抽裸流。"""
    if not have_ffmpeg():
        return False, "ffmpeg 未安装"
    raw = out + ".h264"
    size = os.path.getsize(src)
    end = min(end or size, size)
    n, msg = extract_raw_h264(src, raw, start, end)
    if not n:
        return False, f"未找到有效 NAL 单元（{msg}）"
    rc, log = run([
        _ffmpeg(), "-hide_banner", "-loglevel", "error",
        "-f", "h264", "-i", raw, "-c", "copy",
        "-movflags", "+faststart", "-y", out,
    ], timeout=3600)
    if os.path.exists(raw):
        os.remove(raw)
    ok = rc == 0 and os.path.exists(out) and os.path.getsize(out) > 0
    return ok, log


def extract_raw_h264(path: str, out_path: str, start: int, end: int) -> tuple[int, str]:
    """从文件里暴力提取 H.264/H.265 裸流（Annex-B）。

    仅用于索引彻底不可用的极端情况：按 NAL 起始码切分，保留 VCL NAL。
    """
    key3 = b"\x00\x00\x00\x01"
    key = b"\x00\x00\x01"
    nals: list[bytes] = []
    written = 0
    with open(path, "rb") as fh:
        fh.seek(start)
        pos, chunk_size = start, 8 << 20
        buf = b""
        while pos < end:
            fh.seek(pos)
            chunk = fh.read(min(chunk_size, end - pos))
            if not chunk:
                break
            pos += len(chunk)
            buf += chunk

            idxs: list[int] = []
            i = 0
            while True:
                j = buf.find(key3, i)
                if j < 0:
                    j2 = buf.find(key, i)
                    if j2 < 0:
                        break
                    idxs.append(j2)
                    i = j2 + 3
                else:
                    idxs.append(j)
                    i = j + 4
            if not idxs:
                buf = buf[-8:]
                continue

            for k, s in enumerate(idxs):
                e = idxs[k + 1] if k + 1 < len(idxs) else len(buf)
                nal = buf[s:e]
                if len(nal) < 6:
                    continue
                hdr_off = 4 if nal[:4] == key3 else 3
                nutype = nal[hdr_off] & 0x1F
                if nutype in (1, 2, 3, 4, 5):  # VCL + SEI
                    nals.append(nal)
            buf = buf[-8:]

    if not nals:
        return 0, "无 NAL"
    with open(out_path, "wb") as fh:
        for nal in nals:
            fh.write(nal)
            written += len(nal)
    return written, f"{len(nals)} 个 NAL, {human_bytes(written)}"


def _trim_to_real_duration(path: str, log: str) -> None:
    """把文件裁到实际可解码时长，让播放器进度条反映真实可看内容。"""
    real = probe_real_duration(path)
    if not real or real <= 0:
        return
    rc, _ = run([
        _ffmpeg(), "-hide_banner", "-loglevel", "error",
        "-i", path, "-t", f"{real:.3f}", "-c", "copy",
        "-movflags", "+faststart", "-y", path + ".cut.mp4",
    ], timeout=3600)
    if rc == 0 and os.path.exists(path + ".cut.mp4"):
        shutil.move(path + ".cut.mp4", path)
        log += f"\n    实际可解码时长: {real:.2f}s"


# ------------------------------------------------------------- 对外入口


def choose_strategy(layout: LayoutInfo, container: ContainerInfo,
                    reference: str | None = None) -> tuple[RecoveryStrategy, str]:
    """根据容器类型与数据分布自动选择策略。"""
    fmt = container.primary

    if fmt == FMT_MP4:
        mp4 = probe_mp4(layout.path)
        if mp4.empty_index:
            return RecoveryStrategy.RAW, "索引是空壳（轨道样本表为空），容器不可用，转为抽裸流"
        if layout.layout == LAYOUT_SCATTERED:
            return RecoveryStrategy.SCATTERED, "乱序分块（BT/P2P），整文件容错转封装"
        if mp4.has_index and mp4.faststart:
            return RecoveryStrategy.FFMPEG, "索引在前（faststart），直接容错转封装"
        if mp4.has_index:
            return RecoveryStrategy.MOOV_INJECT, "索引在尾部，用参考文件注入 moov 并重定位偏移"
        return RecoveryStrategy.MOOV_INJECT, "索引缺失，用参考文件注入 moov"

    if fmt in (FMT_MKV, FMT_TS):
        return RecoveryStrategy.FFMPEG, "流式容器（Cues 在尾部不影响顺序解码），直接容错转封装"

    return RecoveryStrategy.RAW, "容器未识别，尝试抽取裸流"


def recover(src: str, out: str | None = None, reference: str | None = None,
            start: int | None = None, end: int | None = None,
            strategy: str = "auto", best: bool = False) -> RecoverResult:
    """从 .td 恢复出可播放的视频片段。

    参数:
        src:       .td 文件路径
        out:       输出路径，默认 ``<名字>_partial.mp4``
        reference: MP4 索引缺失时的参考文件（同一资源、同一编码参数）
        start:     起始字节偏移，默认 0
        end:       结束字节偏移，默认取已下载的连续前缀
        strategy:  ``auto`` 或指定策略名
        best:      乱序下载时取最长连续可播段，而不是从头的前缀
    """
    from .layout import analyze, longest_data_run

    if not os.path.exists(src):
        return RecoverResult(False, None, message=f"文件不存在: {src}")

    layout = analyze(src)
    container = detect_container(src, layout.segments)

    if start is None:
        start = 0
    if end is None:
        if best:
            run_off, run_len = longest_data_run(layout.segments)
            start = run_off
            end = run_off + run_len
        else:
            end = layout.prefix_bytes or layout.logical_size

    if out is None:
        out = default_output_name(src)

    if strategy in ("auto", ""):
        chosen, reason = choose_strategy(layout, container, reference)
    else:
        try:
            chosen = RecoveryStrategy(strategy)
        except ValueError:
            return RecoverResult(False, None, message=f"未知策略: {strategy}")
        reason = "用户指定"

    impl: Callable[..., tuple[bool, str]] = {
        RecoveryStrategy.FFMPEG: strategy_ffmpeg,
        RecoveryStrategy.SCATTERED: strategy_scattered,
        RecoveryStrategy.MOOV_INJECT: strategy_moov_inject,
        RecoveryStrategy.UNTRUNC: strategy_untrunc,
        RecoveryStrategy.RAW: strategy_raw,
    }[chosen]

    kwargs: dict = {"start": start, "end": end}
    if chosen in (RecoveryStrategy.MOOV_INJECT, RecoveryStrategy.UNTRUNC):
        kwargs["reference"] = reference

    ok, msg = impl(src, out, **kwargs)
    duration = probe_real_duration(out) if ok and os.path.exists(out) else None
    return RecoverResult(ok, out if ok else None, chosen, msg, duration, reason)


def default_output_name(src: str) -> str:
    """默认输出名：去掉迅雷临时后缀，加 _partial.mp4。

    迅雷各版本临时后缀不同：
      迅雷 7/11 : movie.mp4.td / movie.mp4.bt.td
      迅雷 9    : movie.mp4.xltd
      其他      : movie.mp4.!ut / movie.mp4.td2

    必须先匹配长的复合后缀，否则 .xltd/.bt.td 会被截错。
    """
    base = os.path.basename(src)
    for ext in (".xltd", ".bt.td", ".xltd.cfg", ".!ut", ".td2", ".td"):
        if base.lower().endswith(ext):
            base = base[: -len(ext)]
            break
    return f"{base}_partial.mp4"
