# thunder-td-recover

> 从迅雷（Xunlei）`.td` 临时文件中恢复**已下载的那一部分**，输出普通可播放视频文件。

[![Python](https://img.shields.io/badge/python-3.8%2B-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey.svg)]()
[![Tests](https://img.shields.io/badge/tests-24%20passed-brightgreen.svg)]()

---

## 为什么要这个工具

迅雷下载视频时，会先创建一个与目标文件**等大的临时文件** `movie.mp4.td`：

- 未下载的部分是磁盘上的**稀疏空洞**，读出来全是 `0x00`
- 已下载的数据按**文件偏移**写入正确位置
- 旁边还有 `movie.mp4.td.cfg`，记录分块索引

所以「只观看已下载的那一部分」在原理上完全可行 —— 但能否成功，取决于**容器的索引是否已下载**，而不是下载百分比：

| 情况 | 能否补全 | 处理方式 |
|---|---|---|
| MP4，moov 在文件头（faststart） | ✅ 直接能 | ffmpeg 容错转封装 |
| MP4，moov 在文件尾（默认） | ⚠️ 需要参考文件 | 注入参考 moov 并重定位样本偏移 |
| MP4，moov 还没下到 | ⚠️ 需要参考文件 | 同上 |
| MKV | ✅ 直接能 | ffmpeg 容错转封装（Cues 缺失只影响跳转） |
| TS | ✅ 直接能 | ffmpeg 容错转封装 |
| BT / P2P 乱序分块 | ✅ 能 | 整文件容错转封装，跳过空洞 |

> ⚠️ **关键区别**：BT 乱序下载时，「已下载 70%」≠「能看 70%」。
> 播放器必须顺序解码，数据之间的空洞会导致卡死。真正能看的只有**最长连续段**。

---

## 安装

```bash
git clone https://github.com/terry65536/thunder-td-recover.git
cd thunder-td-recover
pip install -e .
```

**依赖**：

- Python 3.9+
- **ffmpeg**（强烈建议）—— 工具会自动探测，两种方式任选：
  - `pip install imageio-ffmpeg` —— 跨平台、自带二进制，无需系统包管理器
  - 或装系统版本：Windows `winget install Gyan.FFmpeg` / macOS `brew install ffmpeg` / Linux `apt install ffmpeg`
- **tkinter**（仅 GUI 需要，Windows/macOS 官方 Python 自带）
- **tkinterdnd2**（仅 GUI 拖拽需要）—— 装了才能拖文件；不装也能粘贴路径
  - `pip install ".[gui]"` 或单独 `pip install tkinterdnd2`
- untrunc（可选，仅 moov-inject 失败时兜底）

> 探测顺序：系统 PATH → `imageio-ffmpeg` 自带二进制。
> 所以在 CI 或精简容器里 `pip install imageio-ffmpeg` 就能直接跑。

自检环境：

```bash
tdrecover doctor
```

---

## 使用

### 图形界面（推荐）

```bash
tdrecover-gui
```

界面分三步：**选文件 → 分析 → 恢复**。分析结果会直接告诉你这个临时文件属于哪种情况、建议用哪个策略、能看多少。

**三种导入方式，任选其一：**

1. **拖拽** —— 把文件直接拖进「临时文件」输入框（需 `pip install tkinterdnd2`，已包含在 GUI 依赖里）
2. **粘贴** —— 复制文件路径后 `Ctrl+V` 粘进输入框，按回车或点「分析」即可
3. **浏览** —— 点「浏览…」按钮选文件

三个输入框（临时文件 / 输出文件 / 参考文件）都支持拖拽和粘贴。文件对话框同时显示 `.td` 和 `.xltd`。

> **迅雷版本与后缀**：迅雷 7/11 用 `.td`，迅雷 9 用 `.xltd`，两者都支持。
> 复合后缀如 `movie.mp4.bt.td`、`movie.mp4.xltd` 也能正确推导出输出名。

<p align="center">
  <em>拖拽或粘贴 → 看分析报告 → 一键恢复</em>
</p>

### 命令行

```bash
# 1) 分析：看布局、容器、索引状态、建议策略
tdrecover probe movie.mp4.td

# 2) 恢复（自动选策略）
tdrecover make movie.mp4.td -o out.mp4

# MP4 索引缺失时，提供同源同编码参数的完整文件作参考
tdrecover make movie.mp4.td -o out.mp4 --reference full.mp4

# BT 乱序下载时，取最长连续可播段
tdrecover make movie.mp4.td -o out.mp4 --best

# 强制指定策略
tdrecover make movie.mp4.td -o out.mp4 --strategy scattered

# JSON 输出（便于脚本集成）
tdrecover probe movie.mp4.td --json
```

### 作为库调用

```python
from thunder_td_recover import analyze, detect_container, recover

layout = analyze("movie.mp4.td")
print(f"已下载 {layout.downloaded_ratio:.1%}，连续前缀 {layout.prefix_ratio:.1%}")

result = recover("movie.mp4.td", out="out.mp4")
if result.ok:
    print(f"完成: {result.output}（{result.real_duration:.1f}s）")
```

---

## 工作原理

### 1. 探测物理布局

扫描 `.td`，找出哪些区段有真实数据、哪些是空洞：

```
$ tdrecover probe bt2.td
  完整大小      : 11.72 MB
  已下载数据    : 7.72 MB  (65.9%)
  连续前缀      : 4.00 MB  (34.1%)     ← 真正能连续看的量
  最长连续块    : 4.00 MB @ offset 0
  数据块数      : 2
  容器格式      : mp4
  => 数据被空洞分隔（BT/P2P 乱序下载），只有最长连续段能连续观看
  建议策略      : scattered  (乱序分块（BT/P2P），整文件容错转封装)
```

空洞判定用「零段扫描 + 二分细化边界」，精度到字节级。

### 2. 四种补全策略

| 策略 | 适用 | 原理 |
|---|---|---|
| `ffmpeg` | 索引在前 / 流式容器 | `-err_detect ignore_err -fflags +discardcorrupt -c copy` 容错转封装，画质无损 |
| `moov-inject` | 索引在尾 / 缺失 | 取参考文件的 moov，按 `delta = 目标mdat偏移 - 参考mdat偏移` 重写 stco/co64 样本偏移表 |
| `scattered` | BT / P2P 乱序 | moov 索引仍完整描述每个样本偏移，ffmpeg 按索引跳读，遇空洞跳过，首尾相接成连续可播文件 |
| `raw` | 索引空壳 / 容器不可用 | 暴力提取 H.264/H.265 Annex-B 裸流再封装 |

### 3. 修正时长

容器 moov 声明的是**完整时长**，但尾部是未下载的空洞。工具会全量解码探测**实际可解码时长**，再裁剪输出，让播放器的时长和进度条反映真实可看内容。

---

## 常见问题

**Q：直接把 `.td` 改名成 `.mp4` 行不行？**

只在 **faststart MP4** 上碰巧能用（索引在前）。索引在尾部的 MP4 依然打不开；而且时长会显示完整长度，拖到未下载区域直接卡死。

**Q：为什么「已下载 70%」只能看 34%？**

因为是 BT 乱序下载，数据散布成多个离散块，中间夹着空洞。播放器必须顺序解码，遇到空洞会卡住。可用 `--best` 取最长连续段。

**Q：提示「索引是空壳」怎么办？**

说明这个 `.td` 有 moov 但没写入任何轨道信息（退化/损坏）。工具会自动转 `raw` 策略；若仍失败，建议用迅雷客户端的「边下边播」。

**Q：部分迅雷版本的 BT 任务，`.td` 是分块缓存容器而非媒体文件？**

是的。这时 `probe` 会显示「容器格式：未识别」。需要用迅雷的「边下边播」，或让迅雷转存到本地后再处理。

**Q：最省事的办法是什么？**

迅雷客户端内右键任务 →「边下边播」。它自己知道块索引，不用管索引在头还是在尾。

---

## 开发

```bash
pip install -e ".[dev]"

pytest tests/ -v      # 24 个测试
ruff check src/       # lint
```

## 许可证

[MIT](LICENSE)
