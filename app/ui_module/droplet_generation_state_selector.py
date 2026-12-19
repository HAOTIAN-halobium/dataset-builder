# -*- coding: utf-8 -*-

"""Replaceable non-modal presentation for the generation state selector service."""

from __future__ import annotations

import time
from typing import Any, Callable, Optional


class DropletGenerationStateSelectorWindow:
    """Render a view model and forward only explicit select/confirm actions."""

    def __init__(
        self,
        view_model_provider: Callable[[], dict[str, Any]],
        select_callback: Callable[[str], Any],
        confirm_callback: Callable[[], Any],
        cancel_switch_callback: Optional[Callable[[], Any]] = None,
        *,
        open_finalize_cover_callback: Optional[Callable[[], Any]] = None,
        close_finalize_cover_callback: Optional[Callable[[], Any]] = None,
        finalize_callback: Optional[Callable[[], Any]] = None,
        reopen_finalize_tag_callback: Optional[Callable[[], Any]] = None,
        retry_finalize_callback: Optional[Callable[[], Any]] = None,
        open_timed_fallback_cover_callback: Optional[Callable[[], Any]] = None,
        close_timed_fallback_cover_callback: Optional[Callable[[], Any]] = None,
        timed_fallback_callback: Optional[Callable[[], Any]] = None,
        ui_video_compression_enabled_provider: Optional[Callable[[], bool]] = None,
        ui_video_compression_toggle_callback: Optional[Callable[[bool], Any]] = None,
        notice_callback: Optional[Callable[[str], Any]] = None,
        update_hz: float = 10.0,
        show_operator_controls: bool = True,
    ):
        self.view_model_provider = view_model_provider
        self.select_callback = select_callback
        self.confirm_callback = confirm_callback
        self.cancel_switch_callback = cancel_switch_callback
        self.open_finalize_cover_callback = open_finalize_cover_callback
        self.close_finalize_cover_callback = close_finalize_cover_callback
        self.finalize_callback = finalize_callback
        self.reopen_finalize_tag_callback = reopen_finalize_tag_callback
        self.retry_finalize_callback = retry_finalize_callback
        self.open_timed_fallback_cover_callback = open_timed_fallback_cover_callback
        self.close_timed_fallback_cover_callback = close_timed_fallback_cover_callback
        self.timed_fallback_callback = timed_fallback_callback
        self.ui_video_compression_enabled_provider = (
            ui_video_compression_enabled_provider
        )
        self.ui_video_compression_toggle_callback = (
            ui_video_compression_toggle_callback
        )
        self.notice_callback = notice_callback
        self.show_operator_controls = bool(show_operator_controls)
        self.update_interval = 1.0 / max(1.0, float(update_hz))
        self._root: Any = None
        self._visible = False
        self._last_update = 0.0
        self._last_signature = None
        self._last_point_id = ""
        self._status_var: Any = None
        self._legend_label: Any = None
        self._button_frame: Any = None
        self._buttons: dict[str, Any] = {}
        self._confirm_button: Any = None
        self._cancel_switch_button: Any = None
        self._cover_button: Any = None
        self._safety_canvas: Any = None
        self._operator_finalize_view: dict[str, Any] = {}
        self._timed_fallback_cover_button: Any = None
        self._timed_fallback_canvas: Any = None
        self._operator_timed_fallback_view: dict[str, Any] = {}
        self._last_finalize_attention = False
        self._ui_video_compression_var: Any = None
        self._close_requested = False
        self._lifecycle_state = "new"
        self._close_attempts = 0
        self._last_close_error = ""

    @property
    def is_visible(self):
        return bool(self._visible and self._root is not None)

    @property
    def close_requested(self):
        return bool(self._close_requested)

    def show(self):
        self._ensure_root()
        self._close_requested = False
        self._root.deiconify()
        self._root.lift()
        self._visible = True
        self.refresh(force=True)

    def hide(self):
        if self._root is not None:
            self._root.withdraw()
        self._visible = False

    def request_close(self):
        self._close_requested = True
        self.hide()

    def toggle(self):
        self.hide() if self.is_visible else self.show()

    def close(self):
        root = self._root
        self._visible = False
        if root is None:
            self._lifecycle_state = "closed"
            return True
        self._lifecycle_state = "cleanup_pending"
        self._close_attempts += 1
        try:
            root.destroy()
        except Exception as exc:
            self._last_close_error = f"{type(exc).__name__}: {exc}"
            return False
        self._root = None
        self._reset_root_references()
        self._lifecycle_state = "closed"
        self._last_close_error = ""
        return True

    def get_lifecycle_status(self):
        return {
            "state": self._lifecycle_state,
            "owns_root": self._root is not None,
            "visible": self._visible,
            "close_attempts": self._close_attempts,
            "last_close_error": self._last_close_error,
        }

    def process_events(self, current_time=None):
        now = time.monotonic() if current_time is None else float(current_time)
        view = dict(self.view_model_provider() or {})
        point_id = str(view.get("point_id") or "")
        if point_id and point_id != self._last_point_id and view.get("phase") == "awaiting_selection":
            self.show()
            self._last_point_id = point_id
        finalize = dict(view.get("operator_finalize") or {}) if self.show_operator_controls else {}
        timed_fallback = dict(view.get("operator_timed_fallback") or {}) if self.show_operator_controls else {}
        needs_attention = bool(
            finalize.get("eligible")
            or finalize.get("pending")
            or finalize.get("recovery")
            or timed_fallback.get("eligible")
        )
        if needs_attention and not self._last_finalize_attention:
            self.show()
        self._last_finalize_attention = needs_attention
        if self._root is None or not self._visible or now - self._last_update < self.update_interval:
            return
        self._last_update = now
        try:
            self._root.update_idletasks()
            self._root.update()
            self.refresh(view=view)
        except Exception as exc:
            self._last_point_id = ""
            self._last_finalize_attention = False
            self._notice(f"液滴生成状态选择器异常关闭: {exc}")
            if not self.close():
                self._notice("液滴状态窗口关闭未确认；生命周期仍保留并等待重试。")

    def refresh(self, *, view=None, force=False):
        if self._root is None:
            return
        view = dict(view or self.view_model_provider() or {})
        signature = (
            view.get("point_id"),
            view.get("phase"),
            view.get("selected_state_id"),
            view.get("active_state_id"),
            view.get("active_recipe_id"),
            view.get("runtime_recipe_id"),
            view.get("label_only_mode"),
            round(float(view.get("timed_remaining_sec") or 0.0), 1),
            view.get("failure"),
            view.get("can_select"),
            view.get("can_confirm"),
            view.get("can_cancel_switch"),
            view.get("selection_status_message"),
            tuple(sorted(dict(view.get("operator_finalize") or {}).items())),
            tuple(sorted(dict(view.get("operator_timed_fallback") or {}).items())),
        )
        if not force and signature == self._last_signature:
            return
        self._last_signature = signature
        selected = str(view.get("selected_state_id") or "")
        option_state = "normal" if view.get("can_select") else "disabled"
        for option in list(view.get("options") or []):
            state_id = str(option.get("state_id") or "")
            button = self._buttons.get(state_id)
            if button is None:
                continue
            warning = (
                " !"
                if option.get("warning") and not view.get("label_only_mode")
                else ""
            )
            button.configure(
                text=f"{option.get('short_alias', state_id)}{warning}",
                bg="#2f7d32" if state_id == selected else "#c87800",
                activebackground="#4a9b4e" if state_id == selected else "#e18b0a",
                state=option_state,
            )
        if self._confirm_button is not None:
            self._confirm_button.configure(
                text=(
                    "确认流态标签（不切换卡带）"
                    if view.get("label_only_mode")
                    else "确认状态并应用策略"
                ),
                state="normal" if view.get("can_confirm") else "disabled",
            )
        if self._cancel_switch_button is not None:
            if view.get("label_only_mode"):
                self._cancel_switch_button.pack_forget()
            else:
                self._cancel_switch_button.pack(
                    fill="x", padx=16, pady=(0, 6)
                )
                self._cancel_switch_button.configure(
                    state="normal" if view.get("can_cancel_switch") else "disabled"
                )
        if self._legend_label is not None:
            self._legend_label.configure(
                text=(
                    "橙色：待确认  绿色：已选中；标签不会切换默认视觉卡带"
                    if view.get("label_only_mode")
                    else "橙色：待确认  绿色：已选中  !：尚未分配可用 recipe"
                )
            )
        if self.show_operator_controls:
            self._render_operator_finalize(view)
            self._sync_ui_video_compression_toggle()
        remaining = view.get("timed_remaining_sec")
        timer = "" if remaining is None else f" | 剩余 {float(remaining):.1f}s"
        failure = str(view.get("failure") or "")
        detail = f" | ERROR: {failure}" if failure else ""
        selection_status = str(view.get("selection_status_message") or "").strip()
        selection_detail = f"{selection_status} | " if selection_status else ""
        self._status_var.set(
            f"{selection_detail}{view.get('phase', 'idle')} "
            f"| state={view.get('active_state_id') or selected or '-'} "
            f"| recipe={view.get('active_recipe_id') or view.get('runtime_recipe_id') or '-'}{timer}{detail}"
        )

    def _ensure_root(self):
        if self._root is not None:
            if self._lifecycle_state != "cleanup_pending":
                return
            if not self.close():
                raise RuntimeError("液滴状态窗口上次构造清理尚未完成；请稍后重试")
        try:
            self._build_root_unchecked()
        except BaseException as construction_error:
            self._rollback_partial_root(construction_error)
            raise

    def _build_root_unchecked(self):
        if self._root is not None:
            return
        import tkinter as tk

        root = tk.Tk()
        self._root = root
        self._lifecycle_state = "open"
        root.title("液滴生成状态 / 运行控制")
        root.configure(bg="#171717")
        root.protocol("WM_DELETE_WINDOW", self.request_close)
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        tk.Label(
            root,
            text="液滴生成状态",
            bg="#171717",
            fg="#f0c62a",
            font=("Microsoft YaHei UI", 15, "bold"),
        ).pack(anchor="w", padx=16, pady=(14, 4))
        self._legend_label = tk.Label(
            root,
            text="橙色：待确认  绿色：已选中  !：尚未分配可用 recipe",
            bg="#171717",
            fg="#dddddd",
            font=("Microsoft YaHei UI", 9),
        )
        self._legend_label.pack(anchor="w", padx=16, pady=(0, 10))
        self._button_frame = tk.Frame(root, bg="#171717")
        self._button_frame.pack(fill="both", expand=True, padx=16)
        options = list((self.view_model_provider() or {}).get("options") or [])
        for option in options:
            state_id = str(option["state_id"])
            button = tk.Button(
                self._button_frame,
                text=str(option.get("short_alias") or state_id),
                command=lambda value=state_id: self._select(value),
                bg="#c87800",
                fg="white",
                relief="flat",
                anchor="w",
                padx=12,
                font=("Microsoft YaHei UI", 10),
            )
            button.pack(fill="x", pady=2)
            self._buttons[state_id] = button
        self._confirm_button = tk.Button(
            root,
            text="确认状态并应用策略",
            command=self._confirm,
            bg="#176b8a",
            fg="white",
            relief="flat",
            font=("Microsoft YaHei UI", 11, "bold"),
        )
        self._confirm_button.pack(fill="x", padx=16, pady=(10, 6))
        self._cancel_switch_button = tk.Button(
            root,
            text="取消当前卡带切换",
            command=self._cancel_switch,
            bg="#8a4c17",
            fg="white",
            relief="flat",
            font=("Microsoft YaHei UI", 10),
        )
        self._cancel_switch_button.pack(fill="x", padx=16, pady=(0, 6))

        if (
            self.show_operator_controls
            and self.ui_video_compression_enabled_provider is not None
            and self.ui_video_compression_toggle_callback is not None
        ):
            compression_frame = tk.Frame(root, bg="#202020")
            compression_frame.pack(fill="x", padx=16, pady=(2, 6))
            self._ui_video_compression_var = tk.BooleanVar(
                value=bool(self.ui_video_compression_enabled_provider())
            )
            tk.Checkbutton(
                compression_frame,
                text="将已完成的 UI 视频加入独立压缩队列（保持录像帧率）",
                variable=self._ui_video_compression_var,
                command=self._toggle_ui_video_compression,
                bg="#202020",
                fg="#dddddd",
                activebackground="#202020",
                activeforeground="white",
                selectcolor="#333333",
                anchor="w",
                font=("Microsoft YaHei UI", 9),
            ).pack(fill="x", padx=8, pady=6)

        if self.show_operator_controls:
            safety_group = tk.Frame(root, bg="#171717")
            safety_group.pack(fill="x", padx=16, pady=(6, 2))
        else:
            safety_group = None
        if safety_group is not None:
            self._build_operator_controls(tk, safety_group)

        self._status_var = tk.StringVar(value="awaiting_selection")
        tk.Label(
            root,
            textvariable=self._status_var,
            bg="#171717",
            fg="#dddddd",
            wraplength=680,
            justify="left",
        ).pack(fill="x", padx=16, pady=(2, 14))

        # Fit the complete content on first open while staying inside the
        # current display. Offline mode omits the guarded run controls.
        root.update_idletasks()
        screen_width = max(520, int(root.winfo_screenwidth()))
        screen_height = max(560, int(root.winfo_screenheight()))
        desired_width = max(560, int(root.winfo_reqwidth()) + 24)
        minimum_height = 820 if self.show_operator_controls else 560
        desired_height = max(minimum_height, int(root.winfo_reqheight()) + 24)
        window_width = min(desired_width, max(540, screen_width - 80))
        window_height = min(desired_height, max(540, screen_height - 80))
        root.geometry(f"{window_width}x{window_height}")
        root.minsize(min(540, window_width), min(540, window_height))
        root.withdraw()

    def _rollback_partial_root(self, construction_error: BaseException) -> None:
        self._lifecycle_state = "cleanup_pending"
        self._visible = False
        root = self._root
        if root is None:
            self._reset_root_references()
            self._lifecycle_state = "new"
            return
        try:
            root.destroy()
        except BaseException as cleanup_error:
            self._last_close_error = f"{type(cleanup_error).__name__}: {cleanup_error}"
            if hasattr(construction_error, "add_note"):
                construction_error.add_note(
                    f"generation-state partial-root cleanup failed: {cleanup_error!r}"
                )
            return
        self._root = None
        self._reset_root_references()
        self._lifecycle_state = "new"

    def _reset_root_references(self) -> None:
        self._status_var = None
        self._legend_label = None
        self._button_frame = None
        self._buttons = {}
        self._confirm_button = None
        self._cancel_switch_button = None
        self._cover_button = None
        self._safety_canvas = None
        self._operator_finalize_view = {}
        self._timed_fallback_cover_button = None
        self._timed_fallback_canvas = None
        self._operator_timed_fallback_view = {}
        self._ui_video_compression_var = None

    def _toggle_ui_video_compression(self):
        callback = self.ui_video_compression_toggle_callback
        if self._ui_video_compression_var is None or callback is None:
            return
        requested = bool(self._ui_video_compression_var.get())
        try:
            submission = callback(requested)
        except Exception as exc:
            actual = not requested
            self._notice(f"UI 视频压缩开关更新失败: {exc}")
            self._ui_video_compression_var.set(actual)
            return
        if hasattr(submission, "accepted"):
            if not bool(getattr(submission, "accepted", False)):
                self._sync_ui_video_compression_toggle()
                reason = str(getattr(submission, "reason", "rejected") or "rejected")
                self._notice(f"UI 视频压缩设置请求未入队: {reason}")
                return
            self._ui_video_compression_var.set(requested)
            self._notice(
                "UI 视频压缩设置请求已排队；以主循环更新后的开关状态为准。"
            )
            return
        actual = bool(submission)
        self._ui_video_compression_var.set(actual)
        self._notice(
            "新完成的 UI 视频会加入队列；请稍后运行独立后处理器。"
            if actual
            else "新完成的 UI 视频不再入队；已有队列仍然保留。"
        )

    def _sync_ui_video_compression_toggle(self):
        if (
            self._ui_video_compression_var is None
            or self.ui_video_compression_enabled_provider is None
        ):
            return
        try:
            self._ui_video_compression_var.set(
                bool(self.ui_video_compression_enabled_provider())
            )
        except Exception:
            return

    def _build_operator_controls(self, tk, safety_group):
        """Build live-only guarded controls; offline replay never calls this."""
        tk.Label(
            safety_group,
            text="受保护的运行干预",
            bg="#171717",
            fg="#f0c62a",
            font=("Microsoft YaHei UI", 11, "bold"),
        ).pack(anchor="w", pady=(0, 4))
        tk.Label(
            safety_group,
            text="红色：保留并结束当前点  蓝色：保持压力与视频，改走 6 分钟无测量观察。",
            bg="#171717",
            fg="#bdbdbd",
            font=("Microsoft YaHei UI", 8),
        ).pack(anchor="w", pady=(0, 5))
        safety_body = tk.Frame(safety_group, bg="#171717")
        safety_body.pack(fill="x")
        red_panel = tk.Frame(safety_body, bg="#171717")
        red_panel.pack(side="left", fill="x", expand=True, padx=(0, 8))
        tk.Label(
            red_panel,
            text="结束当前点",
            bg="#171717",
            fg="#ff777b",
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(anchor="w")
        red_body = tk.Frame(red_panel, bg="#171717")
        red_body.pack(fill="x")
        self._cover_button = tk.Button(
            red_body,
            text="开盖",
            command=self._handle_operator_control_button,
            width=6,
            height=2,
            bg="#4a4a4a",
            fg="white",
            activebackground="#626262",
            relief="flat",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self._cover_button.pack(side="left", padx=(0, 10), anchor="center")
        self._safety_canvas = tk.Canvas(
            red_body,
            width=150,
            height=150,
            bg="#171717",
            highlightthickness=0,
            cursor="hand2",
        )
        self._safety_canvas.pack(side="left", anchor="center")
        self._safety_canvas.bind("<Button-1>", self._on_finalize_canvas_click)

        blue_panel = tk.Frame(safety_body, bg="#171717")
        blue_panel.pack(side="left", fill="x", expand=True, padx=(8, 0))
        tk.Label(
            blue_panel,
            text="无法使用稳态判断",
            bg="#171717",
            fg="#69b8ff",
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(anchor="w")
        blue_body = tk.Frame(blue_panel, bg="#171717")
        blue_body.pack(fill="x")
        self._timed_fallback_cover_button = tk.Button(
            blue_body,
            text="开盖",
            command=self._handle_timed_fallback_control_button,
            width=6,
            height=2,
            bg="#4a4a4a",
            fg="white",
            activebackground="#626262",
            relief="flat",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self._timed_fallback_cover_button.pack(
            side="left", padx=(0, 10), anchor="center"
        )
        self._timed_fallback_canvas = tk.Canvas(
            blue_body,
            width=150,
            height=150,
            bg="#171717",
            highlightthickness=0,
            cursor="hand2",
        )
        self._timed_fallback_canvas.pack(side="left", anchor="center")
        self._timed_fallback_canvas.bind(
            "<Button-1>", self._on_timed_fallback_canvas_click
        )


    def ask_yes_no(self, title, message):
        """Show one modal review question owned by the existing Tk window."""

        self._ensure_root()
        from tkinter import messagebox

        return bool(messagebox.askyesno(str(title), str(message), parent=self._root))

    def _render_operator_finalize(self, view):
        control = dict(view.get("operator_finalize") or {})
        self._operator_finalize_view = control
        self._render_timed_fallback(view)
        canvas = self._safety_canvas
        if canvas is None:
            return
        canvas.delete("all")
        eligible = bool(control.get("eligible"))
        armed = bool(control.get("cover_armed"))
        awaiting_tag = bool(control.get("awaiting_tag"))
        tag_submitted = bool(control.get("tag_submitted"))
        recovery = bool(control.get("recovery"))
        retry_safe = bool(control.get("retry_safe"))
        mode_label = str(control.get("mode_label") or "当前模式")
        button_label = str(control.get("button_label") or "结束\n当前点")
        if self._cover_button is not None:
            if awaiting_tag:
                small_label = "填标签"
                small_enabled = self.reopen_finalize_tag_callback is not None
            elif tag_submitted:
                small_label = "已提交"
                small_enabled = False
            elif recovery and retry_safe:
                small_label = "重试"
                small_enabled = self.retry_finalize_callback is not None
            elif armed:
                small_label = "合盖"
                small_enabled = eligible
            else:
                small_label = "开盖"
                small_enabled = eligible and not recovery
            self._cover_button.configure(
                text=small_label,
                state="normal" if small_enabled else "disabled",
                bg="#8b5a00" if armed else "#4a4a4a",
            )

        canvas.create_text(
            75,
            8,
            text=mode_label,
            anchor="n",
            fill="#d6d6d6",
            font=("Microsoft YaHei UI", 8),
        )
        if awaiting_tag:
            self._draw_cover(canvas, "正在结束\n等待标签")
            return
        if tag_submitted:
            self._draw_cover(canvas, "标签已提交\n等待视频收尾")
            return
        if recovery:
            self._draw_cover(canvas, "收尾异常\n请检查")
            return
        if not eligible:
            self._draw_cover(canvas, "安全保护罩\n当前锁定")
            return
        if not armed:
            self._draw_cover(canvas, "安全保护罩\n已关闭")
            return

        canvas.create_oval(
            24,
            24,
            136,
            136,
            fill="#d71920",
            outline="#ff767b",
            width=3,
            tags=("finalize_action",),
        )
    def _render_timed_fallback(self, view):
        control = dict(view.get("operator_timed_fallback") or {})
        self._operator_timed_fallback_view = control
        canvas = self._timed_fallback_canvas
        if canvas is None:
            return
        canvas.delete("all")
        eligible = bool(control.get("eligible"))
        armed = bool(control.get("cover_armed"))
        if self._timed_fallback_cover_button is not None:
            self._timed_fallback_cover_button.configure(
                text="合盖" if armed else "开盖",
                state="normal" if eligible else "disabled",
                bg="#155d91" if armed else "#4a4a4a",
            )
        canvas.create_text(
            75,
            8,
            text=str(control.get("mode_label") or "定时观察"),
            anchor="n",
            fill="#d6d6d6",
            font=("Microsoft YaHei UI", 8),
        )
        if not eligible:
            self._draw_cover(canvas, "蓝色保护罩\n当前锁定")
            return
        if not armed:
            self._draw_cover(canvas, "蓝色保护罩\n已关闭")
            return
        canvas.create_oval(
            24,
            24,
            136,
            136,
            fill="#1478bd",
            outline="#72c6ff",
            width=3,
            tags=("timed_fallback_action",),
        )
        canvas.create_text(
            80,
            80,
            text=str(control.get("button_label") or "转入\n6 min 观察"),
            fill="white",
            justify="center",
            font=("Microsoft YaHei UI", 11, "bold"),
            tags=("timed_fallback_action",),
        )
    @staticmethod
    def _draw_cover(canvas, text):
        canvas.create_rectangle(
            18,
            22,
            142,
            142,
            fill="#303030",
            outline="#8c8c8c",
            width=3,
        )
        canvas.create_line(28, 34, 132, 130, fill="#595959", width=2)
        canvas.create_text(
            80,
            82,
            text=text,
            fill="#f0f0f0",
            justify="center",
            font=("Microsoft YaHei UI", 10, "bold"),
        )

    def _handle_operator_control_button(self):
        control = dict(self._operator_finalize_view or {})
        try:
            callback = None
            rejected_message = "当前操作未被流程接受。"
            if control.get("awaiting_tag"):
                callback = self.reopen_finalize_tag_callback
                rejected_message = "当前标签窗口不能重开。"
            elif control.get("recovery"):
                if control.get("retry_safe"):
                    callback = self.retry_finalize_callback
                    rejected_message = "当前收尾事务不能安全重试。"
            elif control.get("cover_armed"):
                callback = self.close_finalize_cover_callback
                rejected_message = "当前安全保护罩不能关闭。"
            else:
                callback = self.open_finalize_cover_callback
                rejected_message = "当前录制状态不能打开安全保护罩。"
            if callback is None:
                self._notice(rejected_message)
                return
            submission = callback()
            self.refresh(force=True)
            self._report_submission(submission, rejected_message)
        except Exception as exc:
            self._notice(str(exc))

    def _on_finalize_canvas_click(self, event):
        control = dict(self._operator_finalize_view or {})
        if not control.get("eligible") or not control.get("cover_armed"):
            return
        dx = float(getattr(event, "x", 0)) - 80.0
        dy = float(getattr(event, "y", 0)) - 80.0
        if dx * dx + dy * dy > 56.0 * 56.0:
            return
        try:
            if self.finalize_callback is None:
                self._notice("当前结束操作未被流程接受。")
                return
            submission = self.finalize_callback()
            self.refresh(force=True)
            self._report_submission(submission, "当前结束操作未被流程接受。")
        except Exception as exc:
            self._notice(str(exc))

    def _handle_timed_fallback_control_button(self):
        control = dict(self._operator_timed_fallback_view or {})
        try:
            callback = None
            rejected_message = "当前录制状态不能打开蓝色保护罩。"
            if control.get("cover_armed"):
                callback = self.close_timed_fallback_cover_callback
                rejected_message = "当前蓝色保护罩不能关闭。"
            else:
                callback = self.open_timed_fallback_cover_callback
            if callback is None:
                self._notice(rejected_message)
                return
            submission = callback()
            self.refresh(force=True)
            self._report_submission(submission, rejected_message)
        except Exception as exc:
            self._notice(str(exc))

    def _on_timed_fallback_canvas_click(self, event):
        control = dict(self._operator_timed_fallback_view or {})
        if not control.get("eligible") or not control.get("cover_armed"):
            return
        dx = float(getattr(event, "x", 0)) - 80.0
        dy = float(getattr(event, "y", 0)) - 80.0
        if dx * dx + dy * dy > 56.0 * 56.0:
            return
        try:
            if self.timed_fallback_callback is None:
                self._notice("当前定时观察操作未被流程接受。")
                return
            submission = self.timed_fallback_callback()
            self.refresh(force=True)
            self._report_submission(submission, "当前定时观察操作未被流程接受。")
        except Exception as exc:
            self._notice(str(exc))

    def _select(self, state_id):
        try:
            submission = self.select_callback(state_id)
            self.refresh(force=True)
            self._report_submission(submission, "当前状态选择未被流程接受。")
        except Exception as exc:
            self._notice(str(exc))

    def _confirm(self):
        try:
            submission = self.confirm_callback()
            self.refresh(force=True)
            self._report_submission(submission, "当前状态未被流程接受。")
        except Exception as exc:
            self._notice(str(exc))

    def _cancel_switch(self):
        if self.cancel_switch_callback is None:
            return
        try:
            submission = self.cancel_switch_callback()
            self.refresh(force=True)
            self._report_submission(submission, "当前切换已完成或无法取消。")
        except Exception as exc:
            self._notice(str(exc))

    def _report_submission(self, submission: Any, rejected_message: str) -> bool:
        if hasattr(submission, "accepted"):
            if bool(getattr(submission, "accepted", False)):
                self._notice("请求已排队；以主循环更新后的状态为准。")
                return True
            reason = str(getattr(submission, "reason", "rejected") or "rejected")
            self._notice(f"{rejected_message} ({reason})")
            return False
        if submission is True:
            return True
        self._notice(rejected_message)
        return False

    def _notice(self, message):
        if self._status_var is not None:
            self._status_var.set(str(message))
        if self.notice_callback is not None:
            try:
                self.notice_callback(str(message))
            except Exception:
                pass
