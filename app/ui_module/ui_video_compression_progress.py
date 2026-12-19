"""Progress window owned by the independent UI-video postprocessor."""

from __future__ import annotations

from typing import Any


class UiVideoCompressionProgressWindow:
    """Present compression progress without owning recording behavior."""

    def __init__(self) -> None:
        self._root: Any = None
        self._title_var: Any = None
        self._detail_var: Any = None
        self._progress: Any = None

    def handle_event(self, event: dict[str, Any]) -> None:
        phase = str(event.get("phase") or "")
        if phase == "start":
            self._show(int(event.get("total") or 0))
        elif phase in {"file_start", "file_done"}:
            self._update(event)
        elif phase == "done":
            self.close()

    def _show(self, total: int) -> None:
        if total <= 0 or self._root is not None:
            return
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk()
        self._root = root
        root.title("正在压缩 UI 视频")
        root.configure(bg="#171717")
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", root.bell)
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        self._title_var = tk.StringVar(value=f"准备压缩 0/{total}")
        self._detail_var = tk.StringVar(
            value="请勿关闭独立后处理程序；完成后窗口会自动关闭。"
        )
        tk.Label(
            root,
            textvariable=self._title_var,
            bg="#171717",
            fg="#f0c62a",
            font=("Microsoft YaHei UI", 12, "bold"),
        ).pack(fill="x", padx=18, pady=(16, 6))
        tk.Label(
            root,
            textvariable=self._detail_var,
            bg="#171717",
            fg="#dddddd",
            wraplength=460,
            justify="left",
            font=("Microsoft YaHei UI", 9),
        ).pack(fill="x", padx=18, pady=(0, 10))
        self._progress = ttk.Progressbar(
            root,
            orient="horizontal",
            mode="determinate",
            maximum=max(1, total),
            length=440,
        )
        self._progress.pack(fill="x", padx=18, pady=(0, 18))
        root.update_idletasks()
        width = max(500, int(root.winfo_reqwidth()) + 20)
        height = max(150, int(root.winfo_reqheight()) + 20)
        x = max(0, (root.winfo_screenwidth() - width) // 2)
        y = max(0, (root.winfo_screenheight() - height) // 2)
        root.geometry(f"{width}x{height}+{x}+{y}")
        root.update()

    def _update(self, event: dict[str, Any]) -> None:
        if self._root is None:
            return
        current = int(event.get("current") or 0)
        total = max(1, int(event.get("total") or 1))
        filename = str(event.get("filename") or "")
        if str(event.get("phase") or "") == "file_done":
            self._progress["value"] = current
            status = "完成" if event.get("status") == "passed" else "失败，已保留原文件"
            self._title_var.set(f"压缩进度 {current}/{total}：{status}")
        else:
            self._progress["value"] = max(0, current - 1)
            self._title_var.set(f"正在压缩 {current}/{total}")
        self._detail_var.set(
            f"{filename}\n请勿关闭独立后处理程序；完成后窗口会自动关闭。"
        )
        self._root.update_idletasks()
        self._root.update()

    def close(self) -> None:
        root = self._root
        self._root = None
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass
