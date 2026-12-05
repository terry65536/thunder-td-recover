"""命令行接口。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from . import __version__
from .container import detect_container, probe_mp4
from .layout import analyze
from .recover import RecoveryStrategy, choose_strategy, recover
from .utils import have_ffprobe, human_bytes


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tdrecover",
        description="从迅雷 .td 临时文件中恢复已下载的可播放视频片段",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  tdrecover probe movie.mp4.td                    分析 .td 布局与容器
  tdrecover make  movie.mp4.td                    恢复已下载部分
  tdrecover make  movie.mp4.td -o out.mp4          指定输出路径
  tdrecover make  movie.mp4.td --reference full.mp4  MP4 索引缺失时提供参考文件
  tdrecover make  movie.mp4.td --best             乱序下载时取最长连续段
  tdrecover make  movie.mp4.td --strategy scattered  强制指定策略
  tdrecover doctor                                检查依赖环境
""",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="命令")

    # probe
    p_probe = sub.add_parser("probe", help="分析 .td 文件的布局与容器")
    p_probe.add_argument("file", help=".td 文件路径")
    p_probe.add_argument("--json", action="store_true", help="以 JSON 输出")

    # make
    p_make = sub.add_parser("make", help="恢复已下载的可播放片段")
    p_make.add_argument("file", help=".td 文件路径")
    p_make.add_argument("-o", "--output", help="输出文件路径")
    p_make.add_argument("--reference", help="参考文件（MP4 索引缺失时使用，同源同编码参数）")
    p_make.add_argument("--from", dest="start", type=int, help="起始字节偏移")
    p_make.add_argument("--to", dest="end", type=int, help="结束字节偏移")
    p_make.add_argument("--strategy", default="auto",
                        choices=["auto"] + [s.value for s in RecoveryStrategy],
                        help="补全策略（默认 auto 自动选择）")
    p_make.add_argument("--best", action="store_true",
                        help="乱序下载时取最长连续可播段，而不是从头的前缀")
    p_make.add_argument("--json", action="store_true", help="以 JSON 输出")

    # doctor
    sub.add_parser("doctor", help="检查依赖环境")

    return parser


def _probe(path: str, as_json: bool) -> int:
    if not os.path.exists(path):
        print(f"[!] 文件不存在: {path}", file=sys.stderr)
        return 1

    layout = analyze(path)
    container = detect_container(path, layout.segments)

    payload: dict[str, Any] = {
        "path": path,
        "logical_size": layout.logical_size,
        "logical_size_h": human_bytes(layout.logical_size),
        "on_disk_size": layout.on_disk_size,
        "sparse": layout.sparse,
        "downloaded_bytes": layout.downloaded_bytes,
        "downloaded_ratio": layout.downloaded_ratio,
        "prefix_bytes": layout.prefix_bytes,
        "prefix_ratio": layout.prefix_ratio,
        "longest_run": {"offset": layout.longest_run_offset,
                        "length": layout.longest_run_bytes},
        "layout": layout.layout,
        "is_scattered": layout.is_scattered,
        "containers": container.formats,
    }

    if container.primary == "mp4":
        mp4 = probe_mp4(path)
        payload["mp4"] = {
            "top_level": mp4.top_level_types,
            "has_index": mp4.has_index,
            "faststart": mp4.faststart,
            "stsd_entries": mp4.stsd_entries,
            "empty_index": mp4.empty_index,
        }

    strategy, reason = choose_strategy(layout, container)
    payload["suggested_strategy"] = strategy.value
    payload["suggested_reason"] = reason

    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print("=" * 66)
    print(f"  迅雷临时文件分析: {os.path.basename(path)}")
    print("=" * 66)
    print(f"  完整大小      : {payload['logical_size_h']}")
    if layout.on_disk_size is not None:
        print(f"  磁盘占用      : {human_bytes(layout.on_disk_size)}   (稀疏文件: {layout.sparse})")
    print(f"  已下载数据    : {human_bytes(layout.downloaded_bytes)}  "
          f"({layout.downloaded_ratio * 100:.1f}%)")
    print(f"  连续前缀      : {human_bytes(layout.prefix_bytes)}  "
          f"({layout.prefix_ratio * 100:.1f}%)")
    print(f"  最长连续块    : {human_bytes(layout.longest_run_bytes)} @ offset {layout.longest_run_offset}")
    print(f"  数据块数      : {layout.data_segments}")
    print(f"  容器格式      : {', '.join(container.formats) if container.formats else '未识别'}")

    mp4_info = payload.get("mp4")
    if mp4_info:
        print(f"  MP4 顶层 box  : {mp4_info['top_level']}")
        if mp4_info["empty_index"]:
            print("  轨道样本表    : 空!（索引是空壳，容器不可用）")
        elif mp4_info["faststart"]:
            print("  => 索引在前，已下载段可直接截断播放")
        elif mp4_info["has_index"]:
            print("  => 索引在尾部，需参考文件重建")
        else:
            print("  => 索引缺失，需参考文件重建")

    if layout.is_scattered:
        print("  => 数据被空洞分隔（BT/P2P 乱序下载），只有最长连续段能连续观看")
    print(f"  建议策略      : {strategy.value}  ({reason})")
    print("=" * 66)
    return 0


def _make(path: str, args: argparse.Namespace) -> int:
    if not os.path.exists(path):
        print(f"[!] 文件不存在: {path}", file=sys.stderr)
        return 1

    layout = analyze(path)
    container = detect_container(path, layout.segments)
    strategy, reason = choose_strategy(layout, container, args.reference)

    print(f"[*] 源文件   : {path}  ({human_bytes(layout.logical_size)})")
    print(f"[*] 容器     : {', '.join(container.formats) if container.formats else '未识别'}")
    print(f"[*] 策略     : {args.strategy if args.strategy != 'auto' else strategy.value}")
    if args.strategy == "auto":
        print(f"            {reason}")

    result = recover(path, out=args.output, reference=args.reference,
                     start=args.start, end=args.end,
                     strategy=args.strategy, best=args.best)

    if args.json:
        print(json.dumps({
            "ok": result.ok, "output": result.output,
            "strategy": result.strategy.value if result.strategy else None,
            "reason": result.reason,
            "real_duration": result.real_duration, "message": result.message,
        }, ensure_ascii=False, indent=2))
        return 0 if result.ok else 2

    if result.ok and result.output:
        size = os.path.getsize(result.output)
        print(f"[✓] 完成: {result.output}  ({human_bytes(size)})")
        if result.real_duration:
            print(f"    实际可播放时长: {result.real_duration:.2f}s")
        print("    用 VLC / PotPlayer 打开即可观看已下载部分")
        if result.message.strip():
            print(f"    {result.message.strip()[-300:]}")
    else:
        print(f"[✗] 失败: {result.message[-1500:]}")
        print()
        if "STSD" in result.message or "no streams" in result.message.lower():
            print("  诊断: 容器索引是空壳（轨道样本表为空），属于退化/损坏的 .td")
            print("   1) 试试 --strategy raw 或 --strategy moov-inject --reference 完整文件")
            print("   2) 这种 .td 通常是迅雷未真正写入索引，建议用迅雷客户端「边下边播」")
            print("   3) 直接用 VLC 打开 .td 本体试一下")
        else:
            print("  可尝试的备选方案:")
            print("   1) 安装 ffmpeg 后重试")
            print("   2) MP4 且索引在尾部: 找一个同源/同编码参数的完整 MP4 作 --reference")
            print("   3) 直接用 VLC 打开 .td 本体（VLC 对容错容限较好）")
            print("   4) 迅雷客户端内右键任务 -> 边下边播（它自己知道块索引）")
    return 0 if result.ok else 2


def _doctor() -> int:
    print("=" * 66)
    print("  tdrecover 环境自检")
    print("=" * 66)
    print(f"  Python        : {sys.version.split()[0]}")
    print(f"  平台          : {sys.platform}")

    from .utils import find_ffmpeg, run

    exe = find_ffmpeg()
    if exe:
        rc, log = run([exe, "-version"], timeout=30)
        first = log.splitlines()[0] if log else ""
        print(f"  ffmpeg        : [✓] {first[:62]}")
        print(f"  ffmpeg 路径   : {exe}")
    else:
        print("  ffmpeg        : [✗] 未找到")
        print("                  安装方式:")
        print("                    pip install imageio-ffmpeg   (跨平台, 自带二进制)")
        print("                    winget install Gyan.FFmpeg   (Windows)")
        print("                    brew install ffmpeg           (macOS)")
        print("                    apt install ffmpeg             (Linux)")

    if have_ffprobe():
        rc, log = run(["ffprobe", "-version"], timeout=30)
        first = log.splitlines()[0] if log else ""
        print(f"  ffprobe       : [✓] {first[:62]}")
    else:
        print("  ffprobe       : [·] 未安装（可选，仅用于辅助诊断）")

    from .utils import which
    exe = which("untrunc")
    print(f"  untrunc       : {'[✓]' if exe else '[·]'} "
          f"{'已安装' if exe else '未安装（可选，仅 moov-inject 失败时需要）'}")

    print("=" * 66)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 1

    if args.command == "probe":
        return _probe(args.file, args.json)
    if args.command == "make":
        return _make(args.file, args)
    if args.command == "doctor":
        return _doctor()
    return 1


if __name__ == "__main__":
    sys.exit(main())
