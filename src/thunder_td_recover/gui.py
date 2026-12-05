"""Tkinter 图形界面。

设计目标：拖个 .td 进去 → 看到分析结果 → 点一下按钮 → 拿到可播放文件。
所有耗时操作都在后台线程跑，界面不卡死。
"""

from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, ttk
from typing import Any

from . import __version__
from .container import detect_container, probe_mp4
from .layout import analyze
from .recover import RecoveryStrategy, choose_strategy, recover
from .utils import human_bytes


class TdRecoverApp(tk.Tk):
    """tdrecover 图形界面主窗口。"""

    def __init__(self) -> None:
        super().__init__()
        self.title(f"迅雷临时文件恢复工具 v{__version__}")
        self.minsize(880, 640)
        self._configure_style()

        # 状态
        self._td_path: str | None = None
        self._output_path: str | None = None
        self._reference_path: str | None = None
        self._analysis: dict[str, Any] | None = None
        self._queue: queue.Queue = queue.Queue()
        self._busy = False

        self._build_ui()
        self._poll_queue()

    # ------------------------------------------------------------ 界面

    def _configure_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 15, "bold"))
        style.configure("Head.TLabel", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("Mono.TLabel", font=("Consolas", 9))
        style.configure("TButton", font=("Microsoft YaHei UI", 9))
        style.configure("TLabel", font=("Microsoft YaHei UI", 9))

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=12)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        # ---- 顶部标题 ----
        header = ttk.Frame(root)
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="迅雷临时文件恢复工具",
                  style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(header, text="从 .td 临时文件中恢复已下载的可播放片段",
                  style="TLabel").grid(row=1, column=0, sticky="w", pady=(2, 0))
        ttk.Button(header, text="环境自检", command=self._on_doctor).grid(
            row=0, column=1, rowspan=2, padx=(10, 0))

        # ---- 文件选择区 ----
        fs = ttk.LabelFrame(root, text="1. 选择临时文件", padding=10)
        fs.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        fs.columnconfigure(1, weight=1)

        ttk.Label(fs, text=".td 文件:").grid(row=0, column=0, sticky="w")
        self._td_var = tk.StringVar()
        ttk.Entry(fs, textvariable=self._td_var, state="readonly").grid(
            row=0, column=1, sticky="ew", padx=6)
        ttk.Button(fs, text="浏览…", command=self._on_pick_td).grid(row=0, column=2)
        ttk.Button(fs, text="分析", command=self._on_analyze).grid(row=0, column=3, padx=(6, 0))

        ttk.Label(fs, text="输出文件:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self._out_var = tk.StringVar()
        ttk.Entry(fs, textvariable=self._out_var, state="readonly").grid(
            row=1, column=1, sticky="ew", padx=6, pady=(8, 0))
        ttk.Button(fs, text="另存为…", command=self._on_pick_out).grid(row=1, column=2, pady=(8, 0))

        ttk.Label(fs, text="参考文件:").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self._ref_var = tk.StringVar()
        ttk.Entry(fs, textvariable=self._ref_var, state="readonly").grid(
            row=2, column=1, sticky="ew", padx=6, pady=(8, 0))
        ttk.Button(fs, text="浏览…", command=self._on_pick_ref).grid(row=2, column=2, pady=(8, 0))
        ttk.Label(fs, text="（MP4 索引缺失时需要，同源同编码参数的完整文件）",
                  style="TLabel").grid(row=2, column=3, sticky="w", padx=(6, 0))

        # ---- 分析结果 + 日志 ----
        mid = ttk.Frame(root)
        mid.grid(row=2, column=0, sticky="nsew", pady=(12, 0))
        mid.columnconfigure(0, weight=1)
        mid.rowconfigure(0, weight=1)

        info_frame = ttk.LabelFrame(mid, text="2. 分析结果", padding=10)
        info_frame.grid(row=0, column=0, sticky="nsew")
        info_frame.columnconfigure(1, weight=1)
        info_frame.rowconfigure(0, weight=1)

        self._info_text = tk.Text(info_frame, height=14, wrap="word",
                                  font=("Consolas", 9), relief="flat", background="#fbfbfb")
        self._info_text.grid(row=0, column=0, sticky="nsew")
        info_scroll = ttk.Scrollbar(info_frame, orient="vertical",
                                    command=self._info_text.yview)
        info_scroll.grid(row=0, column=1, sticky="ns")
        self._info_text.configure(yscrollcommand=info_scroll.set)
        self._info_text.insert("1.0", "选择 .td 文件后点击「分析」查看详情。")

        log_frame = ttk.LabelFrame(mid, text="3. 执行日志", padding=10)
        log_frame.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)

        self._log_text = tk.Text(log_frame, height=14, wrap="word",
                                 font=("Consolas", 9), relief="flat", background="#fbfbfb")
        self._log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical",
                                   command=self._log_text.yview)
        log_scroll.grid(row=0, column=1, sticky="ns")
        self._log_text.configure(yscrollcommand=log_scroll.set)

        # ---- 操作区 ----
        act = ttk.Frame(root)
        act.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        act.columnconfigure(2, weight=1)

        self._best_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(act, text="取最长连续可播段（乱序下载时用）",
                        variable=self._best_var).grid(row=0, column=0, columnspan=2, sticky="w")

        ttk.Label(act, text="策略:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self._strategy_var = tk.StringVar(value="auto")
        cb = ttk.Combobox(act, textvariable=self._strategy_var, state="readonly",
                          width=18, values=["auto"] + [s.value for s in RecoveryStrategy])
        cb.grid(row=1, column=1, sticky="w", padx=6, pady=(8, 0))

        self._start_btn = ttk.Button(act, text="开始恢复", command=self._on_recover)
        self._start_btn.grid(row=1, column=2, sticky="e", pady=(8, 0))

        self._progress = ttk.Progressbar(act, mode="indeterminate", length=180)
        self._progress.grid(row=1, column=3, sticky="e", padx=(10, 0), pady=(8, 0))

        self._status = ttk.Label(root, text="就绪", style="TLabel")
        self._status.grid(row=4, column=0, sticky="w", pady=(8, 0))

    # ------------------------------------------------------------ 工具

    def _log(self, text: str) -> None:
        self._log_text.insert("end", text.rstrip() + "\n")
        self._log_text.see("end")

    def _set_status(self, text: str) -> None:
        self._status.config(text=text)

    def _run_bg(self, fn, *args, **kwargs) -> None:
        """在后台线程跑 fn，结果通过队列回主线程。"""
        if self._busy:
            return
        self._busy = True
        self._start_btn.config(state="disabled")
        self._progress.start(12)
        self._set_status("处理中…")

        def wrapper():
            try:
                result = fn(*args, **kwargs)
                self._queue.put(("ok", result))
            except Exception:
                self._queue.put(("err", traceback.format_exc()))

        threading.Thread(target=wrapper, daemon=True).start()

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "ok":
                    self._on_task_done(payload)
                elif kind == "err":
                    self._on_task_failed(payload)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def _finish(self) -> None:
        self._busy = False
        self._progress.stop()
        self._start_btn.config(state="normal")

    # ------------------------------------------------------------ 事件

    def _on_pick_td(self) -> None:
        path = filedialog.askopenfilename(
            title="选择迅雷临时文件",
            filetypes=[("迅雷临时文件", "*.td"), ("所有文件", "*.*")])
        if not path:
            return
        self._td_path = path
        self._td_var.set(path)
        base = os.path.basename(path)
        for ext in (".td", ".td2"):
            if base.lower().endswith(ext):
                base = base[: -len(ext)]
                break
        self._output_path = os.path.join(os.path.dirname(path), f"{base}_partial.mp4")
        self._out_var.set(self._output_path)
        self._analysis = None
        self._info_text.delete("1.0", "end")
        self._info_text.insert("1.0", "已选择文件，点击「分析」查看详情。")
        self._log(f"已选择: {path}")

    def _on_pick_out(self) -> None:
        initial = self._out_var.get() or "output.mp4"
        path = filedialog.asksaveasfilename(
            title="选择输出文件", defaultextension=".mp4",
            initialfile=os.path.basename(initial),
            filetypes=[("MP4 视频", "*.mp4"), ("所有文件", "*.*")])
        if path:
            self._output_path = path
            self._out_var.set(path)

    def _on_pick_ref(self) -> None:
        path = filedialog.askopenfilename(
            title="选择参考文件（完整视频）",
            filetypes=[("视频文件", "*.mp4 *.mkv *.mov"), ("所有文件", "*.*")])
        if path:
            self._reference_path = path
            self._ref_var.set(path)
            self._log(f"参考文件: {path}")

    def _on_doctor(self) -> None:
        import contextlib
        from io import StringIO

        from .cli import main as cli_main
        buf = StringIO()
        with contextlib.redirect_stdout(buf):
            cli_main(["doctor"])
        self._log(buf.getvalue())

    def _on_analyze(self) -> None:
        if not self._td_path:
            messagebox.showinfo("提示", "请先选择 .td 文件")
            return
        # Tk 变量只能在主线程读取, 必须先取值再交给后台线程
        path = self._td_path
        reference = self._reference_path
        self._run_bg(self._analyze_task, path, reference)

    def _analyze_task(self, path: str, reference: str | None) -> dict[str, Any]:
        layout = analyze(path)
        container = detect_container(path, layout.segments)
        strategy, reason = choose_strategy(layout, container, reference)
        info: dict[str, Any] = {
            "layout": layout, "container": container,
            "strategy": strategy, "reason": reason,
        }
        if container.primary == "mp4":
            info["mp4"] = probe_mp4(path)
        return info

    def _on_task_done(self, payload: Any) -> None:
        self._finish()
        if isinstance(payload, dict) and "layout" in payload:
            self._show_analysis(payload)
            self._set_status("分析完成")
        elif isinstance(payload, dict) and "ok" in payload:
            self._show_result(payload)
        else:
            self._set_status("完成")

    def _on_task_failed(self, tb: str) -> None:
        self._finish()
        self._log(tb)
        self._set_status("出错")
        messagebox.showerror("错误", tb[-800:])

    def _show_analysis(self, info: dict[str, Any]) -> None:
        layout = info["layout"]
        container = info["container"]
        mp4 = info.get("mp4")

        lines = [
            f"文件        : {os.path.basename(layout.path)}",
            f"完整大小    : {human_bytes(layout.logical_size)}",
        ]
        if layout.on_disk_size is not None:
            lines.append(f"磁盘占用    : {human_bytes(layout.on_disk_size)}"
                         f"  (稀疏: {'是' if layout.sparse else '否'})")
        lines += [
            f"已下载数据  : {human_bytes(layout.downloaded_bytes)}  "
            f"({layout.downloaded_ratio * 100:.1f}%)",
            f"连续前缀    : {human_bytes(layout.prefix_bytes)}  "
            f"({layout.prefix_ratio * 100:.1f}%)",
            f"最长连续块  : {human_bytes(layout.longest_run_bytes)} @ {layout.longest_run_offset}",
            f"数据块数    : {layout.data_segments}",
            f"容器格式    : {', '.join(container.formats) if container.formats else '未识别'}",
        ]
        if mp4 is not None:
            lines.append(f"MP4 结构    : {', '.join(mp4.top_level_types)}")
            if mp4.empty_index:
                lines.append("索引状态    : 空壳（轨道样本表为空，容器不可用）")
            elif mp4.faststart:
                lines.append("索引状态    : 在前（faststart），可直接转封装")
            elif mp4.has_index:
                lines.append("索引状态    : 在尾部，需要参考文件重建")
            else:
                lines.append("索引状态    : 缺失，需要参考文件重建")
        if layout.is_scattered:
            lines.append("")
            lines.append("⚠ 数据被空洞分隔（BT/P2P 乱序下载）")
            lines.append("  已下载总量不等于可连续观看的长度")
            lines.append(f"  建议勾选「取最长连续可播段」，当前最长 {human_bytes(layout.longest_run_bytes)}")
        lines += ["", f"建议策略    : {info['strategy'].value}", f"  {info['reason']}"]

        self._info_text.delete("1.0", "end")
        self._info_text.insert("1.0", "\n".join(lines))
        self._log("分析完成")

    def _on_recover(self) -> None:
        if not self._td_path:
            messagebox.showinfo("提示", "请先选择 .td 文件")
            return
        out = self._out_var.get() or self._output_path
        if not out:
            messagebox.showinfo("提示", "请选择输出路径")
            return
        # Tk 变量只能在主线程读取, 先取出所有参数再交给后台线程
        path = self._td_path
        reference = self._reference_path
        strategy = self._strategy_var.get()
        best = bool(self._best_var.get())
        self._run_bg(self._recover_task, path, out, reference, strategy, best)

    def _recover_task(self, path: str, out: str, reference: str | None,
                      strategy: str, best: bool) -> dict[str, Any]:
        result = recover(path, out=out, reference=reference,
                         strategy=strategy, best=best)
        return {
            "ok": result.ok, "output": result.output,
            "message": result.message, "real_duration": result.real_duration,
            "reason": result.reason,
            "strategy": result.strategy.value if result.strategy else None,
        }

    def _show_result(self, payload: dict[str, Any]) -> None:
        if payload.get("ok") and payload.get("output"):
            self._log(f"✓ 恢复成功: {payload['output']}")
            if payload.get("real_duration"):
                self._log(f"  实际可播放时长: {payload['real_duration']:.2f}s")
            self._set_status("恢复成功")
            messagebox.showinfo(
                "完成",
                f"已生成可播放文件:\n{payload['output']}\n\n"
                f"用 VLC / PotPlayer 打开即可观看已下载部分。")
        else:
            self._log(f"✗ 失败: {payload.get('message', '')}")
            self._set_status("失败")
            messagebox.showwarning("失败", payload.get("message", "未知错误")[-600:])


def main() -> int:
    app = TdRecoverApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
