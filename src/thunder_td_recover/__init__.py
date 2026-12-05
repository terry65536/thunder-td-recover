"""thunder-td-recover — 从迅雷 .td 临时文件中恢复已下载的可播放视频片段。

公开 API::

    from thunder_td_recover import analyze, recover, detect_container
"""

from __future__ import annotations

__version__ = "1.0.0"
__author__ = "tdrecover contributors"
__license__ = "MIT"

from .container import (
    ContainerInfo,
    detect_container,
    find_box,
    iter_boxes,
    parse_mp4_boxes,
    probe_mp4,
)
from .layout import (
    LAYOUT_COMPLETE,
    LAYOUT_SCATTERED,
    LAYOUT_SEQUENTIAL,
    LayoutInfo,
    analyze,
    longest_data_run,
    scan_segments,
)
from .recover import (
    RecoverResult,
    RecoveryStrategy,
    choose_strategy,
    recover,
)

__all__ = [
    "__version__",
    "ContainerInfo",
    "detect_container",
    "find_box",
    "iter_boxes",
    "parse_mp4_boxes",
    "probe_mp4",
    "LAYOUT_COMPLETE",
    "LAYOUT_SCATTERED",
    "LAYOUT_SEQUENTIAL",
    "LayoutInfo",
    "analyze",
    "longest_data_run",
    "scan_segments",
    "RecoverResult",
    "RecoveryStrategy",
    "choose_strategy",
    "recover",
]
