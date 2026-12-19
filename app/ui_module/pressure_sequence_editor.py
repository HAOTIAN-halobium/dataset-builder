# -*- coding: utf-8 -*-

"""Modeless pressure-plan editor window; it never controls experiment runtime."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from automation_module.sequences import PressureSequenceEditError
from ui_module.nonblocking_file_dialog import NonBlockingFileDialog


def describe_closed_hysteresis_channel_roles(fixed_logical_name: str) -> str:
    """Return presentation text without moving sequence semantics into Tk."""
    fixed = str(fixed_logical_name or "oil").strip().lower()
    fixed = fixed if fixed in {"oil", "water"} else "oil"
    stepped = "water" if fixed == "oil" else "oil"
    return f"通道角色：固定压力 = {fixed} ｜ 阶跃压力 = {stepped}"


class PressureSequenceEditorWindow:
    """Compact pop-out editor backed only by PressureSequenceEditorService."""

    _DEFAULT_WIDTH = 540
    _DEFAULT_HEIGHT = 880
    _CONTENT_MARGIN = 24
    _SCREEN_MARGIN_X = 32
    _SCREEN_MARGIN_Y = 80
    _REMOVE_GROUP_CONFIRMATION_SEC = 8.0

    def __init__(
        self,
        service,
        *,
        request_preview: Callable[[], Any],
        notice_callback: Optional[Callable[[str], Any]] = None,
        anchor_provider: Optional[Callable[[], Any]] = None,
        blocking_dialog_allowed: Optional[Callable[[], bool]] = None,
        update_hz: float = 12.0,
        file_dialog=None,
        initial_template_dir: Optional[str | Path] = None,
        snapshot_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        command_submitter: Optional[Callable[..., Any]] = None,
        command_outcome_provider: Optional[Callable[[], list[Any]]] = None,
    ):
        self.service = service
        self.request_preview = request_preview
        self.notice_callback = notice_callback
        self.anchor_provider = anchor_provider
        self.blocking_dialog_allowed = blocking_dialog_allowed
        self.snapshot_provider = snapshot_provider
        self.command_submitter = command_submitter
        self.command_outcome_provider = command_outcome_provider
        self.update_interval = 1.0 / max(1.0, float(update_hz))
        self._root: Any = None
        self._tk: Any = None
        self._ttk: Any = None
        self._file_dialog = file_dialog or NonBlockingFileDialog()
        self._initial_template_dir = (
            str(Path(initial_template_dir).resolve())
            if initial_template_dir is not None
            else ""
        )
        self._visible = False
        self._last_update = 0.0
        self._last_signature = None
        self._selected_step_id: Optional[str] = None
        self._row_frame: Any = None
        self._canvas: Any = None
        self._status_var: Any = None
        self._oil_var: Any = None
        self._water_var: Any = None
        self._note_var: Any = None
        self._completion_policy_var: Any = None
        self._condition_duration_var: Any = None
        self._requires_confirmation_var: Any = None
        self._auto_advance_var: Any = None
        self._limits_var: Any = None
        self._selected_var: Any = None
        self._mode_var: Any = None
        self._basis_oil_var: Any = None
        self._basis_water_var: Any = None
        self._basis_status_var: Any = None
        self._basis_confirm_button: Any = None
        self._confirm_plan_button: Any = None
        self._basis_override_armed = False
        self._row_widgets: Dict[str, tuple[Any, Any]] = {}
        self._canvas_window_id: Any = None
        self._load_template_button: Any = None
        self._template_path_var: Any = None
        self._step_config_frame: Any = None
        self._fixed_channel_var: Any = None
        self._step_channel_role_var: Any = None
        self._stepped_channel_var: Any = None
        self._fixed_target_var: Any = None
        self._initiation_target_var: Any = None
        self._step_size_var: Any = None
        self._closure_target_var: Any = None
        self._row_edit_buttons: list[Any] = []
        self._remove_group_button: Any = None
        self._remove_group_confirmation_step_id: Optional[str] = None
        self._remove_group_confirmation_deadline = 0.0
        self._window_width = self._DEFAULT_WIDTH
        self._window_height = self._DEFAULT_HEIGHT
        self._canvas_resize_after_id: Any = None
        self._pending_canvas_width: Optional[int] = None
        self._startup_profile_window: Any = None
        self._startup_profile_vars: Dict[str, Any] = {}
        self._startup_profile_cleanup_pending = False
        self._startup_profile_last_error = ""
        self._pending_commands: Dict[int, Dict[str, Any]] = {}
        self._submitted_action_by_id: Dict[int, str] = {}
        self._pending_action_ids: Dict[str, int] = {}
        self._lifecycle_state = "new"
        self._close_attempts = 0
        self._last_close_errors: list[str] = []

    @property
    def is_visible(self) -> bool:
        return bool(self._visible and self._root is not None)

    def toggle(self) -> None:
        if self.is_visible:
            self.hide()
        else:
            self.show()

    def show(self) -> None:
        self._ensure_root()
        self._position_next_to_main()
        self._root.deiconify()
        self._root.lift()
        self._visible = True
        self.refresh(force=True)

    def hide(self) -> None:
        self._flush_service()
        self._clear_remove_group_confirmation()
        if self._root is not None:
            self._root.withdraw()
        self._visible = False

    def close(self) -> bool:
        if self.command_submitter is None:
            self._flush_service()
        self._lifecycle_state = "cleanup_pending"
        self._close_attempts += 1
        errors: list[str] = []
        root = self._root
        if root is not None and self._canvas_resize_after_id is not None:
            try:
                root.after_cancel(self._canvas_resize_after_id)
                self._canvas_resize_after_id = None
                self._pending_canvas_width = None
            except Exception as exc:
                errors.append(f"after_cancel: {type(exc).__name__}: {exc}")
        self._visible = False
        profile_window = self._startup_profile_window
        if profile_window is not None:
            try:
                profile_window.destroy()
            except Exception as exc:
                self._startup_profile_cleanup_pending = True
                self._startup_profile_last_error = f"{type(exc).__name__}: {exc}"
                errors.append(f"profile_destroy: {type(exc).__name__}: {exc}")
            else:
                self._startup_profile_window = None
                self._startup_profile_vars = {}
                self._startup_profile_cleanup_pending = False
                self._startup_profile_last_error = ""
        if root is not None:
            try:
                root.destroy()
            except Exception as exc:
                errors.append(f"root_destroy: {type(exc).__name__}: {exc}")
            else:
                self._root = None
                self._startup_profile_window = None
                self._canvas_resize_after_id = None
                self._pending_canvas_width = None
        close_dialog = getattr(self._file_dialog, "close", None)
        if callable(close_dialog):
            try:
                if close_dialog() is False:
                    errors.append("file_dialog_close: exit not confirmed")
            except Exception as exc:
                errors.append(f"file_dialog_close: {type(exc).__name__}: {exc}")
        if self._root is None and self._startup_profile_window is None:
            self._pending_commands.clear()
            self._submitted_action_by_id.clear()
            self._pending_action_ids.clear()
        self._last_close_errors = errors[-8:]
        if errors or self._root is not None or self._startup_profile_window is not None:
            return False
        self._reset_root_references()
        self._lifecycle_state = "closed"
        return True

    def get_lifecycle_status(self) -> Dict[str, Any]:
        dialog_status = getattr(self._file_dialog, "get_status", None)
        return {
            "state": self._lifecycle_state,
            "owns_root": self._root is not None,
            "owns_startup_profile": self._startup_profile_window is not None,
            "startup_profile_cleanup_pending": self._startup_profile_cleanup_pending,
            "startup_profile_last_error": self._startup_profile_last_error,
            "owns_resize_callback": self._canvas_resize_after_id is not None,
            "pending_command_count": len(self._pending_commands),
            "pending_actions": sorted(self._pending_action_ids),
            "close_attempts": self._close_attempts,
            "last_close_errors": list(self._last_close_errors),
            "file_dialog": dialog_status() if callable(dialog_status) else {},
        }

    def process_events(self, current_time: Optional[float] = None) -> None:
        self._poll_command_outcomes()
        self._poll_file_dialog()
        if self._root is None or not self._visible:
            return
        now = float(current_time if current_time is not None else time.monotonic())
        self._expire_remove_group_confirmation(now)
        if now - self._last_update < self.update_interval:
            return
        self._last_update = now
        try:
            self._root.update_idletasks()
            self._root.update()
            if self._visible:
                self.refresh()
        except Exception as exc:
            if self.notice_callback is not None:
                try:
                    self.notice_callback(f"压力序列编辑器异常关闭: {exc}")
                except Exception:
                    pass
            if not self.close():
                self._notice("压力序列编辑器关闭未确认；生命周期仍保留并等待重试。", error=True)

    def refresh(self, *, force: bool = False) -> None:
        if self._root is None:
            return
        snapshot = self._snapshot()
        signature = self._snapshot_signature(snapshot)
        if not force and signature == self._last_signature:
            return
        self._last_signature = signature
        self._render_rows(snapshot)
        self._render_limits(snapshot.get("safety_limits", {}))
        self._render_mode_and_basis(snapshot)
        if self._auto_advance_var is not None:
            self._auto_advance_var.set(
                bool(snapshot.get("auto_advance_enabled", False))
            )
        self._render_manual_priming_status(snapshot)
        if self._load_template_button is not None:
            self._load_template_button.configure(
                state="normal" if snapshot.get("can_load_template") else "disabled"
            )
        if self._selected_step_id:
            selected = self._find_row(snapshot, self._selected_step_id)
            if selected is None:
                self._selected_step_id = None
            elif force:
                self._load_selected_values(selected)
        self._update_remove_group_button(snapshot)
        self._selected_var.set(
            f"Selected: {self._selected_step_id or '-'} | "
            f"Active queue: {snapshot.get('active_step_count', 0)}"
        )

    def _ensure_root(self) -> None:
        if self._lifecycle_state == "cleanup_pending":
            if not self.close():
                raise RuntimeError("压力序列窗口上次构造清理尚未完成；请稍后重试")
        elif self._root is not None:
            return
        try:
            self._build_root_unchecked()
        except BaseException as construction_error:
            self._rollback_partial_root(construction_error)
            raise

    def _build_root_unchecked(self) -> None:
        if self._root is not None:
            return
        import tkinter as tk
        from tkinter import ttk

        self._tk = tk
        self._ttk = ttk
        root = tk.Tk()
        self._root = root
        self._lifecycle_state = "open"
        root.withdraw()
        root.title("Pressure Sequence Editor")
        root.geometry(f"{self._DEFAULT_WIDTH}x{self._DEFAULT_HEIGHT}")
        root.resizable(False, False)
        root.configure(bg="#171717")
        root.protocol("WM_DELETE_WINDOW", self.hide)
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass

        style = ttk.Style(root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Editor.TFrame", background="#171717")
        style.configure("Card.TFrame", background="#242424")
        style.configure("Editor.TLabel", background="#171717", foreground="#eeeeee")
        style.configure("Muted.TLabel", background="#171717", foreground="#aaaaaa")
        style.configure("Title.TLabel", background="#171717", foreground="#e3bd22", font=("Segoe UI", 13, "bold"))
        style.configure("Row.TButton", font=("Segoe UI", 9), padding=(4, 3))
        style.configure("Primary.TButton", font=("Segoe UI", 9, "bold"), padding=(7, 5))

        outer = ttk.Frame(root, style="Editor.TFrame", padding=12)
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer, style="Editor.TFrame")
        header.pack(fill="x")
        ttk.Label(header, text="PRESSURE SEQUENCE", style="Title.TLabel").pack(side="left")
        ttk.Button(header, text="收回", command=self.hide).pack(side="right")
        ttk.Button(header, text="恢复上次", command=self._resume_latest_run).pack(side="right", padx=(0, 4))
        ttk.Button(header, text="新运行", command=self._start_new_run).pack(side="right", padx=(0, 4))
        self._limits_var = tk.StringVar(value="Pump limits: checking...")
        ttk.Label(outer, textvariable=self._limits_var, style="Muted.TLabel").pack(fill="x", pady=(4, 8))

        mode_row = ttk.Frame(outer, style="Editor.TFrame")
        mode_row.pack(fill="x", pady=(0, 6))
        self._mode_var = tk.StringVar(value="模式：自定义")
        ttk.Label(mode_row, textvariable=self._mode_var, style="Editor.TLabel").pack(side="left")
        ttk.Button(
            mode_row,
            text="自定义模式",
            command=lambda: self._select_mode("custom"),
        ).pack(side="right")
        ttk.Button(
            mode_row,
            text="启动模式",
            command=lambda: self._select_mode("startup"),
        ).pack(side="right", padx=(0, 4))
        ttk.Button(
            mode_row,
            text="阶跃模式",
            command=lambda: self._select_mode("step"),
        ).pack(side="right", padx=(0, 4))
        self._auto_advance_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            outer,
            text="自动执行下一工况（仍遵守逐点人工确认标志和安全闸门）",
            variable=self._auto_advance_var,
            command=self._set_auto_advance,
        ).pack(fill="x", pady=(0, 6))
        ttk.Button(
            outer,
            text="实验平台启动配置...",
            command=self._show_platform_startup_profile,
            style="Primary.TButton",
        ).pack(fill="x", pady=(0, 6))

        basis_row = ttk.Frame(outer, style="Editor.TFrame")
        basis_row.pack(fill="x", pady=(0, 6))
        ttk.Label(basis_row, text="运行基点 O/W", style="Muted.TLabel").pack(side="left")
        self._basis_oil_var = tk.StringVar(value="")
        self._basis_water_var = tk.StringVar(value="")
        ttk.Entry(basis_row, textvariable=self._basis_oil_var, width=7).pack(side="left", padx=(6, 2))
        ttk.Entry(basis_row, textvariable=self._basis_water_var, width=7).pack(side="left", padx=(2, 4))
        self._basis_confirm_button = ttk.Button(
            basis_row,
            text="确认基点",
            command=self._confirm_startup_basis,
        )
        self._basis_confirm_button.pack(side="right")
        self._basis_status_var = tk.StringVar(value="启动模式每次运行必须重新确认基点")
        ttk.Label(
            outer,
            textvariable=self._basis_status_var,
            style="Muted.TLabel",
        ).pack(fill="x", pady=(0, 6))

        self._step_config_frame = ttk.Frame(outer, style="Card.TFrame", padding=7)
        step_title = ttk.Frame(self._step_config_frame, style="Card.TFrame")
        step_title.pack(fill="x")
        ttk.Label(
            step_title,
            text="动态闭合滞回阶跃组",
            style="Editor.TLabel",
        ).pack(side="left")
        ttk.Label(
            step_title,
            text="仅生成计划，不控制泵",
            style="Muted.TLabel",
        ).pack(side="right")
        step_fields = ttk.Frame(self._step_config_frame, style="Card.TFrame")
        step_fields.pack(fill="x", pady=(6, 0))
        self._fixed_channel_var = tk.StringVar(value="oil")
        self._fixed_target_var = tk.StringVar(value="")
        self._initiation_target_var = tk.StringVar(value="")
        self._step_size_var = tk.StringVar(value="")
        self._closure_target_var = tk.StringVar(value="")
        self._step_channel_role_var = tk.StringVar(
            value=describe_closed_hysteresis_channel_roles("oil")
        )
        self._stepped_channel_var = tk.StringVar(value="water")
        ttk.Label(
            step_fields,
            textvariable=self._step_channel_role_var,
            style="Muted.TLabel",
        ).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 5))
        ttk.Label(step_fields, text="固定压力通道", style="Muted.TLabel").grid(row=1, column=0, sticky="w")
        fixed_channel_box = ttk.Combobox(
            step_fields,
            textvariable=self._fixed_channel_var,
            values=("oil", "water"),
            state="readonly",
            width=7,
        )
        fixed_channel_box.grid(row=1, column=1, sticky="ew", padx=(4, 8))
        fixed_channel_box.bind(
            "<<ComboboxSelected>>",
            lambda _event: self._refresh_step_channel_role_text(),
        )
        ttk.Label(step_fields, text="固定通道压力", style="Muted.TLabel").grid(row=1, column=2, sticky="w")
        ttk.Entry(step_fields, textvariable=self._fixed_target_var, width=8).grid(row=1, column=3, sticky="ew", padx=(4, 0))
        ttk.Label(step_fields, text="阶跃压力通道", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=(5, 0))
        ttk.Label(step_fields, textvariable=self._stepped_channel_var, style="Editor.TLabel").grid(row=2, column=1, sticky="w", padx=(4, 8), pady=(5, 0))
        ttk.Label(step_fields, text="阶跃起始压力", style="Muted.TLabel").grid(row=2, column=2, sticky="w", pady=(5, 0))
        ttk.Entry(step_fields, textvariable=self._initiation_target_var, width=8).grid(row=2, column=3, sticky="ew", padx=(4, 0), pady=(5, 0))
        ttk.Label(step_fields, text="阶跃步长", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=(5, 0))
        ttk.Entry(step_fields, textvariable=self._step_size_var, width=8).grid(row=3, column=1, sticky="ew", padx=(4, 8), pady=(5, 0))
        ttk.Label(step_fields, text="阶跃闭合上限", style="Muted.TLabel").grid(row=3, column=2, sticky="w", pady=(5, 0))
        ttk.Entry(step_fields, textvariable=self._closure_target_var, width=8).grid(row=3, column=3, sticky="ew", padx=(4, 0), pady=(5, 0))
        ttk.Button(
            step_fields,
            text="生成锁定阶跃组",
            command=self._create_closed_hysteresis_group,
            style="Primary.TButton",
        ).grid(row=4, column=0, columnspan=4, sticky="ew", pady=(7, 0))
        for column in range(4):
            step_fields.columnconfigure(column, weight=1 if column in {1, 3} else 0)

        list_card = ttk.Frame(outer, style="Card.TFrame", padding=6)
        list_card.pack(fill="both", expand=True)
        self._canvas = tk.Canvas(list_card, bg="#242424", highlightthickness=0, height=260)
        scrollbar = ttk.Scrollbar(list_card, orient="vertical", command=self._canvas.yview)
        self._row_frame = ttk.Frame(self._canvas, style="Card.TFrame")
        self._row_frame.bind(
            "<Configure>",
            lambda _event: self._canvas.configure(scrollregion=self._canvas.bbox("all")),
        )
        self._canvas_window_id = self._canvas.create_window(
            (0, 0), window=self._row_frame, anchor="nw"
        )
        self._canvas.bind(
            "<Configure>",
            self._schedule_canvas_window_resize,
        )
        self._canvas.bind(
            "<MouseWheel>",
            lambda event: self._canvas.yview_scroll(
                int(-1 * (event.delta / 120)),
                "units",
            ),
        )
        self._canvas.configure(yscrollcommand=scrollbar.set)
        self._canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        detail = ttk.Frame(outer, style="Editor.TFrame")
        detail.pack(fill="x", pady=(10, 0))
        self._selected_var = tk.StringVar(value="Selected: -")
        ttk.Label(detail, textvariable=self._selected_var, style="Editor.TLabel").grid(row=0, column=0, columnspan=4, sticky="w")
        ttk.Label(detail, text="Oil", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Label(detail, text="Water", style="Muted.TLabel").grid(row=1, column=2, sticky="w", padx=(12, 0), pady=(6, 0))
        self._oil_var = tk.StringVar(value="0.0")
        self._water_var = tk.StringVar(value="0.0")
        ttk.Entry(detail, textvariable=self._oil_var, width=12).grid(row=1, column=1, sticky="ew", pady=(6, 0))
        ttk.Entry(detail, textvariable=self._water_var, width=12).grid(row=1, column=3, sticky="ew", pady=(6, 0))
        ttk.Label(detail, text="NOTE", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=(6, 0))
        self._note_var = tk.StringVar(value="")
        ttk.Entry(detail, textvariable=self._note_var).grid(row=2, column=1, columnspan=3, sticky="ew", pady=(6, 0))
        ttk.Label(detail, text="完成策略", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=(6, 0))
        self._completion_policy_var = tk.StringVar(value="steady_state")
        ttk.Combobox(
            detail,
            textvariable=self._completion_policy_var,
            values=("steady_state", "fixed_duration", "operator", "pressure_ready"),
            state="readonly",
            width=16,
        ).grid(row=3, column=1, sticky="ew", pady=(6, 0))
        ttk.Label(detail, text="时长(s)", style="Muted.TLabel").grid(row=3, column=2, sticky="w", padx=(12, 0), pady=(6, 0))
        self._condition_duration_var = tk.StringVar(value="")
        ttk.Entry(detail, textvariable=self._condition_duration_var, width=12).grid(row=3, column=3, sticky="ew", pady=(6, 0))
        self._requires_confirmation_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            detail,
            text="执行前需要操作者确认",
            variable=self._requires_confirmation_var,
        ).grid(row=4, column=0, columnspan=4, sticky="w", pady=(5, 0))
        detail.columnconfigure(1, weight=1)
        detail.columnconfigure(3, weight=1)

        edit_buttons = ttk.Frame(outer, style="Editor.TFrame")
        edit_buttons.pack(fill="x", pady=(8, 0))
        add_button = ttk.Button(edit_buttons, text="+ 新增", command=self._add)
        add_button.pack(side="left", fill="x", expand=True)
        apply_button = ttk.Button(edit_buttons, text="应用修改", command=self._apply_update)
        apply_button.pack(side="left", fill="x", expand=True, padx=4)
        duplicate_button = ttk.Button(edit_buttons, text="复制", command=self._duplicate)
        duplicate_button.pack(side="left", fill="x", expand=True)
        exclude_button = ttk.Button(edit_buttons, text="排除/恢复", command=self._toggle_excluded)
        exclude_button.pack(side="left", fill="x", expand=True, padx=(4, 0))
        self._row_edit_buttons = [add_button, apply_button, duplicate_button, exclude_button]

        self._remove_group_button = ttk.Button(
            outer,
            text="移除未执行阶跃组",
            command=self._remove_pending_locked_group,
        )
        self._remove_group_button.pack(fill="x", pady=(5, 0))
        self._remove_group_button.configure(state="disabled")

        file_buttons = ttk.Frame(outer, style="Editor.TFrame")
        file_buttons.pack(fill="x", pady=(8, 0))
        self._load_template_button = ttk.Button(
            file_buttons,
            text="打开模板",
            command=self._load_template,
        )
        self._load_template_button.pack(side="left", fill="x", expand=True)
        ttk.Button(file_buttons, text="另存模板", command=self._export_template).pack(side="left", fill="x", expand=True, padx=(4, 0))
        ttk.Button(
            file_buttons,
            text="隔离损坏计划",
            command=self._quarantine_corrupt_plan,
        ).pack(side="left", fill="x", expand=True, padx=(4, 0))

        self._template_path_var = tk.StringVar(value="")
        path_row = ttk.Frame(outer, style="Editor.TFrame")
        path_row.pack(fill="x", pady=(5, 0))
        ttk.Entry(path_row, textvariable=self._template_path_var).pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(
            path_row,
            text="按路径打开",
            command=self._load_template_from_path,
        ).pack(side="left", padx=(4, 0))

        self._confirm_plan_button = ttk.Button(
            outer,
            text="确认计划并进入预览",
            command=self._confirm_plan,
            style="Primary.TButton",
        )
        self._confirm_plan_button.pack(fill="x", pady=(10, 0))
        self._status_var = tk.StringVar(
            value="新增/按钮操作立即保存；字段修改请点“应用修改”。"
        )
        ttk.Label(outer, textvariable=self._status_var, style="Muted.TLabel", wraplength=420).pack(fill="x", pady=(6, 0))
        self._fit_window_to_content()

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
            self._last_close_errors = [
                f"partial_root_destroy: {type(cleanup_error).__name__}: {cleanup_error}"
            ]
            if hasattr(construction_error, "add_note"):
                construction_error.add_note(
                    f"pressure-editor partial-root cleanup failed: {cleanup_error!r}"
                )
            return
        self._root = None
        self._reset_root_references()
        self._lifecycle_state = "new"

    def _reset_root_references(self) -> None:
        self._tk = None
        self._ttk = None
        self._row_frame = None
        self._canvas = None
        self._status_var = None
        self._oil_var = None
        self._water_var = None
        self._note_var = None
        self._completion_policy_var = None
        self._condition_duration_var = None
        self._requires_confirmation_var = None
        self._auto_advance_var = None
        self._limits_var = None
        self._selected_var = None
        self._mode_var = None
        self._basis_oil_var = None
        self._basis_water_var = None
        self._basis_status_var = None
        self._basis_confirm_button = None
        self._confirm_plan_button = None
        self._row_widgets = {}
        self._canvas_window_id = None
        self._load_template_button = None
        self._template_path_var = None
        self._step_config_frame = None
        self._fixed_channel_var = None
        self._step_channel_role_var = None
        self._stepped_channel_var = None
        self._fixed_target_var = None
        self._initiation_target_var = None
        self._step_size_var = None
        self._closure_target_var = None
        self._row_edit_buttons = []
        self._remove_group_button = None
        self._canvas_resize_after_id = None
        self._pending_canvas_width = None
        self._startup_profile_window = None
        self._startup_profile_vars = {}
        self._startup_profile_cleanup_pending = False
        self._startup_profile_last_error = ""
        self._remove_group_confirmation_step_id = None
        self._remove_group_confirmation_deadline = 0.0

    def _show_platform_startup_profile(self) -> None:
        """Open a presentation-only editor backed by the service contract."""

        if self._root is None:
            return
        if self._startup_profile_window is not None:
            if not self._startup_profile_cleanup_pending:
                try:
                    self._startup_profile_window.deiconify()
                    self._startup_profile_window.lift()
                    return
                except BaseException as reuse_error:
                    self._startup_profile_cleanup_pending = True
                    self._startup_profile_last_error = (
                        f"{type(reuse_error).__name__}: {reuse_error}"
                    )
            if not self._destroy_startup_profile_window():
                raise RuntimeError(
                    "实验平台启动配置子窗上次构造清理尚未完成；请稍后重试"
                )
        try:
            self._build_platform_startup_profile_unchecked()
        except BaseException as construction_error:
            if self._startup_profile_window is not None:
                self._startup_profile_cleanup_pending = True
                if not self._destroy_startup_profile_window() and hasattr(
                    construction_error, "add_note"
                ):
                    construction_error.add_note(
                        "startup-profile partial-window cleanup failed: "
                        f"{self._startup_profile_last_error}"
                    )
            raise

    def _build_platform_startup_profile_unchecked(self) -> None:
        if self._root is None:
            return
        snapshot = self._snapshot()
        profile = dict(snapshot.get("platform_startup_profile") or {})
        if not profile and self.snapshot_provider is None:
            profile = dict(self.service.get_platform_startup_profile() or {})
        if not profile:
            self._notice("系统未配置实验平台启动 profile", error=True)
            return
        conditioning = dict(profile.get("conditioning") or {})
        basis = dict(profile.get("basis") or {})
        tk = self._tk
        ttk = self._ttk
        window = tk.Toplevel(self._root)
        self._startup_profile_window = window
        window.title("实验平台启动配置")
        window.resizable(False, False)
        window.configure(bg="#171717")
        window.transient(self._root)
        window.protocol("WM_DELETE_WINDOW", window.withdraw)

        frame = ttk.Frame(window, style="Editor.TFrame", padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="PLATFORM STARTUP", style="Title.TLabel").grid(
            row=0, column=0, columnspan=4, sticky="w"
        )
        ttk.Label(
            frame,
            text=(
                "仅生成/审计计划，不直接控制泵。优先级：本次输入 > profile > 系统默认。"
            ),
            style="Muted.TLabel",
            wraplength=430,
        ).grid(row=1, column=0, columnspan=4, sticky="w", pady=(2, 10))

        values = {
            "conditioning_oil": conditioning.get("oil_mbar", ""),
            "conditioning_water": conditioning.get("water_mbar", ""),
            "conditioning_duration": conditioning.get("duration_sec", ""),
            "basis_oil": basis.get("oil_mbar", ""),
            "basis_water": basis.get("water_mbar", ""),
            "basis_wait": "" if basis.get("wait_sec") is None else basis.get("wait_sec"),
        }
        self._startup_profile_vars = {
            key: tk.StringVar(value=str(value)) for key, value in values.items()
        }
        labels = (
            ("预处理油压", "conditioning_oil", 2, 0),
            ("预处理水压", "conditioning_water", 2, 2),
            ("预处理保持(s)", "conditioning_duration", 3, 0),
            ("运行基点油压", "basis_oil", 4, 0),
            ("运行基点水压", "basis_water", 4, 2),
            ("基点等待(s)", "basis_wait", 5, 0),
        )
        for label, key, row, column in labels:
            ttk.Label(frame, text=label, style="Muted.TLabel").grid(
                row=row, column=column, sticky="w", pady=3
            )
            ttk.Entry(
                frame,
                textvariable=self._startup_profile_vars[key],
                width=13,
            ).grid(row=row, column=column + 1, sticky="ew", padx=(5, 12), pady=3)
        self._startup_profile_vars["manual_priming_required"] = tk.BooleanVar(
            value=bool(profile.get("manual_priming_required", True))
        )
        ttk.Checkbutton(
            frame,
            text="执行前必须确认人工液路已建立",
            variable=self._startup_profile_vars["manual_priming_required"],
        ).grid(row=6, column=0, columnspan=4, sticky="w", pady=(8, 4))
        status = snapshot
        priming_text = (
            "液路确认：已记录"
            if status.get("manual_priming_confirmed")
            else "液路确认：待记录（鼠标按钮或主界面 Y）"
        )
        self._startup_profile_vars["status"] = tk.StringVar(value=priming_text)
        ttk.Label(
            frame,
            textvariable=self._startup_profile_vars["status"],
            style="Muted.TLabel",
        ).grid(row=7, column=0, columnspan=4, sticky="w", pady=(0, 8))
        ttk.Button(
            frame,
            text="确认液路已建立 (Y)",
            command=self._confirm_manual_priming_from_profile,
        ).grid(row=8, column=0, columnspan=2, sticky="ew", padx=(0, 4))
        ttk.Button(
            frame,
            text="应用为当前空计划",
            command=self._apply_platform_startup_profile,
            style="Primary.TButton",
        ).grid(row=8, column=2, columnspan=2, sticky="ew", padx=(4, 0))
        for column in range(4):
            frame.columnconfigure(column, weight=1)
        window.bind("<y>", lambda _event: self._confirm_manual_priming_from_profile())
        window.bind("<Y>", lambda _event: self._confirm_manual_priming_from_profile())
        window.update_idletasks()
        window.geometry(f"{max(470, window.winfo_reqwidth())}x{window.winfo_reqheight()}")
        self._startup_profile_cleanup_pending = False
        self._startup_profile_last_error = ""

    def _destroy_startup_profile_window(self) -> bool:
        window = self._startup_profile_window
        if window is None:
            self._startup_profile_cleanup_pending = False
            self._startup_profile_last_error = ""
            self._startup_profile_vars = {}
            return True
        try:
            window.destroy()
        except BaseException as exc:
            self._startup_profile_cleanup_pending = True
            self._startup_profile_last_error = f"{type(exc).__name__}: {exc}"
            return False
        self._startup_profile_window = None
        self._startup_profile_vars = {}
        self._startup_profile_cleanup_pending = False
        self._startup_profile_last_error = ""
        return True

    def _apply_platform_startup_profile(self) -> None:
        variables = self._startup_profile_vars
        self._run_action(
            lambda: self._invoke_service(
                "apply_platform_startup_profile",
                conditioning_oil_mbar=float(variables["conditioning_oil"].get()),
                conditioning_water_mbar=float(variables["conditioning_water"].get()),
                conditioning_duration_sec=float(variables["conditioning_duration"].get()),
                basis_oil_mbar=float(variables["basis_oil"].get()),
                basis_water_mbar=float(variables["basis_water"].get()),
                basis_wait_sec=float(variables["basis_wait"].get()),
                manual_priming_required=bool(
                    variables["manual_priming_required"].get()
                ),
            ),
            "实验平台启动配置已生成当前运行计划",
        )

    def _confirm_manual_priming_from_profile(self) -> None:
        try:
            result = self._invoke_service(
                "confirm_manual_priming",
                confirmation_source="editor_mouse"
            )
        except Exception as exc:
            self._notice(str(exc), error=True)
            return
        if self._track_submission(
            result,
            "已记录：人工液路建立完成",
            success_callback=self._handle_manual_priming_result,
        ):
            return
        self._handle_manual_priming_result(result)

    def _handle_manual_priming_result(self, _result: Any) -> None:
        status_var = self._startup_profile_vars.get("status")
        if status_var is not None:
            status_var.set("液路确认：已记录")
        self._notice("已记录：人工液路建立完成")

    def _render_manual_priming_status(self, snapshot: Dict[str, Any]) -> None:
        status_var = self._startup_profile_vars.get("status")
        if status_var is None:
            return
        status_var.set(
            "液路确认：已记录"
            if snapshot.get("manual_priming_confirmed")
            else "液路确认：待记录（鼠标按钮或主界面 Y）"
        )

    def _fit_window_to_content(self) -> None:
        """Choose one fixed size that exposes every control at the current DPI."""
        if self._root is None:
            return
        self._root.update_idletasks()
        screen_width = int(self._root.winfo_screenwidth())
        screen_height = int(self._root.winfo_screenheight())
        requested_width = int(self._root.winfo_reqwidth()) + self._CONTENT_MARGIN
        requested_height = int(self._root.winfo_reqheight()) + self._CONTENT_MARGIN
        available_width = max(320, screen_width - self._SCREEN_MARGIN_X)
        available_height = max(640, screen_height - self._SCREEN_MARGIN_Y)
        self._window_width = min(
            max(self._DEFAULT_WIDTH, requested_width),
            available_width,
        )
        self._window_height = min(
            max(self._DEFAULT_HEIGHT, requested_height),
            available_height,
        )
        self._root.geometry(f"{self._window_width}x{self._window_height}")
        self._root.minsize(self._window_width, self._window_height)

    def _schedule_canvas_window_resize(self, event: Any) -> None:
        """Coalesce Configure bursts instead of re-entering Tk during OS resize."""
        if self._root is None or self._canvas is None:
            return
        self._pending_canvas_width = max(1, int(getattr(event, "width", 1)))
        if self._canvas_resize_after_id is not None:
            try:
                self._root.after_cancel(self._canvas_resize_after_id)
            except Exception:
                pass
        try:
            self._canvas_resize_after_id = self._root.after_idle(
                self._apply_canvas_window_resize
            )
        except Exception:
            self._canvas_resize_after_id = None

    def _apply_canvas_window_resize(self) -> None:
        width = self._pending_canvas_width
        self._canvas_resize_after_id = None
        self._pending_canvas_width = None
        if (
            width is None
            or self._root is None
            or self._canvas is None
            or self._canvas_window_id is None
        ):
            return
        try:
            self._canvas.itemconfigure(self._canvas_window_id, width=width)
        except Exception:
            return

    def _render_rows(self, snapshot: Dict[str, Any]) -> None:
        tk = self._tk
        channel_items = list(
            dict(snapshot.get("pressure_channel_configuration") or {}).get(
                "channels"
            )
            or []
        )

        def pressure_text(values: Dict[str, Any]) -> str:
            return "  ".join(
                f"{str(channel.get('display_name') or channel.get('channel_id')).upper()} "
                f"{float(values.get(str(channel.get('channel_id')), 0.0)):.1f}"
                for channel in channel_items
            )

        basis_text = pressure_text(dict(snapshot.get("basis_pressures_mbar") or {}))
        self._row_widgets.clear()
        for child in self._row_frame.winfo_children():
            child.destroy()
        rows = list(snapshot.get("rows") or [])
        if not rows:
            self._ttk.Label(
                self._row_frame,
                text="当前序列为空。输入压力后点击“新增”。",
                style="Editor.TLabel",
            ).pack(fill="x", padx=8, pady=12)
            return
        for row in rows:
            selected = row.get("step_id") == self._selected_step_id
            container = tk.Frame(
                self._row_frame,
                bg="#365f7d" if selected else "#303030",
                padx=3,
                pady=3,
            )
            container.pack(fill="x", pady=2)
            up_state = "normal" if row.get("can_move_up") else "disabled"
            down_state = "normal" if row.get("can_move_down") else "disabled"
            tk.Button(container, text="▲", width=2, state=up_state, command=lambda sid=row["step_id"]: self._move(sid, -1)).pack(side="left")
            tk.Button(container, text="▼", width=2, state=down_state, command=lambda sid=row["step_id"]: self._move(sid, 1)).pack(side="left", padx=(2, 5))
            row_mode = str(row.get("mode") or "").lower()
            if row_mode == "startup":
                targets = pressure_text(dict(row.get("target_pressures_mbar") or {}))
                label = (
                    f"{int(row.get('display_index', 0)):02d}  "
                    f"{basis_text} -> {targets} -> basis {basis_text} | "
                    f"{str(row.get('status', '-')).upper()}"
                )
            elif row_mode == "step":
                metadata = dict(row.get("metadata") or {})
                segment = str(metadata.get("segment_id") or "STEP")
                visit = int(metadata.get("visit_index", 1) or 1)
                label = (
                    f"{int(row.get('display_index', 0)):02d}  "
                    f"{segment} v{visit}  "
                    f"{pressure_text(dict(row.get('target_pressures_mbar') or {}))}  "
                    f"{str(row.get('status', '-')).upper()}"
                )
            else:
                label = (
                    f"{int(row.get('display_index', 0)):02d}  "
                    f"{pressure_text(dict(row.get('target_pressures_mbar') or {}))}  "
                    f"{str(row.get('status', '-')).upper()}"
                )
            row_button = tk.Button(
                container,
                text=label,
                anchor="w",
                bg="#365f7d" if selected else "#3a3a3a",
                fg="#ffffff",
                activebackground="#4c7897",
                activeforeground="#ffffff",
                relief="flat",
                command=lambda sid=row["step_id"]: self._select(sid),
            )
            row_button.pack(side="left", fill="x", expand=True)
            self._row_widgets[str(row["step_id"])] = (container, row_button)

    def _render_limits(self, limits: Dict[str, Any]) -> None:
        parts = []
        for name in ("oil", "water"):
            item = limits.get(name, {}) if isinstance(limits, dict) else {}
            if not isinstance(item, dict):
                continue
            minimum = item.get("safe_min_mbar")
            maximum = item.get("safe_max_mbar")
            if minimum is not None and maximum is not None:
                parts.append(f"{name.upper()} {float(minimum):.1f}~{float(maximum):.1f}")
        self._limits_var.set("Safe range: " + " | ".join(parts) if parts else "Safe range: unavailable")

    def _render_mode_and_basis(self, snapshot: Dict[str, Any]) -> None:
        mode = str(snapshot.get("builder_mode") or "custom").lower()
        channel_block_reason = str(
            snapshot.get("runtime_channel_block_reason") or ""
        )
        confirmed = bool(snapshot.get("basis_confirmed"))
        reconfirm_allowed = bool(snapshot.get("basis_reconfirm_allowed", True))
        mode_label = {"startup": "启动", "step": "动态闭合滞回阶跃"}.get(mode, "自定义")
        self._mode_var.set(f"模式：{mode_label}")
        if self._step_config_frame is not None:
            if mode == "step":
                self._step_config_frame.pack(fill="x", pady=(0, 7), before=self._canvas.master)
            else:
                self._step_config_frame.pack_forget()
        for button in self._row_edit_buttons:
            button.configure(state="disabled" if mode == "step" else "normal")
        if channel_block_reason:
            for button in self._row_edit_buttons:
                button.configure(state="disabled")
            self._basis_status_var.set(
                "仅作者/数据模式：" + channel_block_reason
            )
            self._basis_confirm_button.configure(state="disabled", text="硬件不支持")
            self._confirm_plan_button.configure(state="disabled")
            self._basis_override_armed = False
            return
        if mode not in {"startup", "step"}:
            self._basis_status_var.set("运行基点仅在启动/阶跃模式使用；当前不会参与执行")
            self._basis_confirm_button.configure(state="disabled", text="确认基点")
            self._confirm_plan_button.configure(state="normal")
            self._basis_override_armed = False
            return
        self._basis_confirm_button.configure(state="normal")
        if confirmed:
            self._basis_oil_var.set(f"{float(snapshot.get('basis_oil_mbar', 0.0)):.1f}")
            self._basis_water_var.set(f"{float(snapshot.get('basis_water_mbar', 0.0)):.1f}")
            self._basis_status_var.set("本次运行基点已由操作者确认")
            self._basis_confirm_button.configure(
                text="重新确认基点" if reconfirm_allowed else "运行中已锁定",
                state="normal" if reconfirm_allowed else "disabled",
            )
            self._confirm_plan_button.configure(state="normal")
            return
        remembered = snapshot.get("remembered_basis", {})
        if isinstance(remembered, dict) and remembered.get("available"):
            if not str(self._basis_oil_var.get() or "").strip():
                self._basis_oil_var.set(f"{float(remembered['oil_mbar']):.1f}")
            if not str(self._basis_water_var.get() or "").strip():
                self._basis_water_var.set(f"{float(remembered['water_mbar']):.1f}")
            self._basis_status_var.set("已显示上次输入值，但尚未确认，不能执行")
        else:
            self._basis_status_var.set("无默认基点：请输入并明确确认本次运行基点")
        self._basis_confirm_button.configure(
            text="再次确认偏差" if self._basis_override_armed else "确认基点"
        )
        self._confirm_plan_button.configure(state="disabled")

    def _select_mode(self, mode: str) -> None:
        messages = {
            "startup": "已选择启动模式；请确认基点",
            "step": "已选择动态闭合滞回阶跃模式；请确认基点并配置锁定组",
            "custom": "已选择自定义模式",
        }
        self._run_action(
            lambda: self._invoke_service("select_mode", mode),
            messages.get(mode, "压力序列模式已更新"),
        )
        self._basis_override_armed = False

    def _confirm_startup_basis(self) -> None:
        try:
            result = self._invoke_service(
                "confirm_startup_basis",
                self._basis_oil_var.get(),
                self._basis_water_var.get(),
                override_out_of_tolerance=self._basis_override_armed,
            )
        except Exception as exc:
            self._notice(str(exc), error=True)
            return
        if self._track_submission(
            result,
            "本次运行基点已明确确认并记忆输入值",
            success_callback=self._handle_basis_confirmation_result,
        ):
            return
        self._handle_basis_confirmation_result(result)

    def _handle_basis_confirmation_result(self, result: Any) -> None:
        result = dict(result or {})
        if result.get("requires_override"):
            self._basis_override_armed = True
            self._notice(
                "当前实压与基点偏差超过容差；请核对后再次点击确认基点",
                error=True,
            )
            self.refresh(force=True)
            return
        self._basis_override_armed = False
        self._notice("本次运行基点已明确确认并记忆输入值")
        self.refresh(force=True)

    def _create_closed_hysteresis_group(self) -> None:
        fixed = str(self._fixed_channel_var.get() or "").strip().lower()
        stepped = "water" if fixed == "oil" else "oil"
        self._run_action(
            lambda: self._invoke_service(
                "add_closed_hysteresis_group",
                fixed_logical_name=fixed,
                stepped_logical_name=stepped,
                fixed_target_mbar=self._fixed_target_var.get(),
                initiation_target_mbar=self._initiation_target_var.get(),
                step_mbar=self._step_size_var.get(),
                closure_target_mbar=self._closure_target_var.get(),
                note=self._note_var.get(),
            ),
            "锁定阶跃组已生成；下降边界将在运行时按人工确认动态展开",
            select_result=True,
        )

    def _refresh_step_channel_role_text(self) -> None:
        if self._step_channel_role_var is None or self._fixed_channel_var is None:
            return
        fixed = str(self._fixed_channel_var.get() or "oil").strip().lower()
        fixed = fixed if fixed in {"oil", "water"} else "oil"
        stepped = "water" if fixed == "oil" else "oil"
        self._step_channel_role_var.set(
            describe_closed_hysteresis_channel_roles(fixed)
        )
        if self._stepped_channel_var is not None:
            self._stepped_channel_var.set(stepped)

    def _select(self, step_id: str) -> None:
        step_id = str(step_id)
        previous_step_id = self._selected_step_id
        if previous_step_id == step_id:
            return
        saved_change = self._save_selected_if_changed()
        if saved_change is None:
            return
        self._selected_step_id = str(step_id)
        row = self._find_row(self._snapshot(), self._selected_step_id)
        if row is not None:
            self._load_selected_values(row)
        if saved_change:
            self.refresh(force=True)
            return
        self._set_row_highlight(previous_step_id, selected=False)
        self._set_row_highlight(self._selected_step_id, selected=True)
        self._selected_var.set(
            f"Selected: {self._selected_step_id or '-'} | "
            f"Active queue: {self._snapshot().get('active_step_count', 0)}"
        )
        self._update_remove_group_button(self._snapshot())

    def _save_selected_if_changed(self) -> Optional[bool]:
        """Save a pending-row field edit before selection/preview changes."""
        valid, edit_payload = self._collect_selected_edit_payload()
        if not valid:
            return None
        if edit_payload is None:
            return False
        step_id = str(edit_payload.pop("step_id"))
        try:
            result = self._invoke_service("update", step_id, **edit_payload)
        except Exception as exc:
            self._notice(str(exc), error=True)
            return None
        if not self._track_submission(result, "上一行字段修改已自动保存"):
            self._notice("上一行字段修改已自动保存")
        return True

    def _collect_selected_edit_payload(
        self,
    ) -> tuple[bool, Optional[Dict[str, Any]]]:
        if not self._selected_step_id:
            return True, None
        snapshot = self._snapshot()
        row = self._find_row(snapshot, self._selected_step_id)
        if row is None or not row.get("editable"):
            return True, None
        try:
            oil = round(float(self._oil_var.get()), 1)
            water = round(float(self._water_var.get()), 1)
        except (TypeError, ValueError):
            self._notice("压力必须是数字", error=True)
            return False, None
        note = str(self._note_var.get() or "")
        policy = str(self._completion_policy_var.get() or "steady_state")
        try:
            duration = self._duration_input()
        except (TypeError, ValueError):
            self._notice("固定时长必须是数字", error=True)
            return False, None
        requires_confirmation = bool(self._requires_confirmation_var.get())
        changed = bool(
            oil != float(row.get("target_oil_mbar", 0.0))
            or water != float(row.get("target_water_mbar", 0.0))
            or note != str(row.get("note") or "")
            or policy != str(row.get("completion_policy") or "steady_state")
            or duration != row.get("condition_duration_sec")
            or requires_confirmation
            != bool(row.get("requires_operator_confirmation", True))
        )
        if not changed:
            return True, None
        return True, {
            "step_id": str(self._selected_step_id),
            "oil_mbar": oil,
            "water_mbar": water,
            "note": note,
            "completion_policy": policy,
            "condition_duration_sec": duration,
            "requires_operator_confirmation": requires_confirmation,
        }

    def _set_row_highlight(self, step_id: Optional[str], *, selected: bool) -> None:
        if not step_id:
            return
        widgets = self._row_widgets.get(str(step_id))
        if widgets is None:
            return
        container, row_button = widgets
        container.configure(bg="#365f7d" if selected else "#303030")
        row_button.configure(bg="#365f7d" if selected else "#3a3a3a")

    def _load_selected_values(self, row: Dict[str, Any]) -> None:
        self._oil_var.set(f"{float(row.get('target_oil_mbar', 0.0)):.1f}")
        self._water_var.set(f"{float(row.get('target_water_mbar', 0.0)):.1f}")
        self._note_var.set(str(row.get("note") or ""))
        self._completion_policy_var.set(
            str(row.get("completion_policy") or "steady_state")
        )
        duration = row.get("condition_duration_sec")
        self._condition_duration_var.set("" if duration is None else f"{float(duration):g}")
        self._requires_confirmation_var.set(
            bool(row.get("requires_operator_confirmation", True))
        )

    def _add(self) -> None:
        self._run_action(
            lambda: self._invoke_service(
                "add",
                self._oil_var.get(),
                self._water_var.get(),
                self._note_var.get(),
                completion_policy=self._completion_policy_var.get(),
                condition_duration_sec=self._duration_input(),
                requires_operator_confirmation=self._requires_confirmation_var.get(),
            ),
            "压力点已新增并自动保存",
            select_result=True,
        )

    def _apply_update(self) -> None:
        self._require_selection_action(
            lambda sid: self._invoke_service(
                "update",
                sid,
                oil_mbar=self._oil_var.get(),
                water_mbar=self._water_var.get(),
                note=self._note_var.get(),
                completion_policy=self._completion_policy_var.get(),
                condition_duration_sec=self._duration_input(),
                requires_operator_confirmation=self._requires_confirmation_var.get(),
            ),
            "压力点修改已保存",
        )

    def _duration_input(self) -> Optional[float]:
        text = str(self._condition_duration_var.get() or "").strip()
        return None if not text else float(text)

    def _set_auto_advance(self) -> None:
        try:
            enabled = self._invoke_service(
                "set_auto_advance_enabled",
                bool(self._auto_advance_var.get())
            )
        except Exception as exc:
            self._notice(str(exc), error=True)
            self.refresh(force=True)
            return
        if self._track_submission(
            enabled,
            "自动推进设置已更新",
            success_callback=lambda actual: self._notice(
                "自动推进已开启" if bool(actual) else "自动推进已关闭"
            ),
        ):
            return
        self._notice("自动推进已开启" if enabled else "自动推进已关闭")
        self.refresh(force=True)

    def _duplicate(self) -> None:
        self._require_selection_action(
            lambda sid: self._invoke_service("duplicate", sid),
            "已在选中行下方复制压力点",
            select_result=True,
        )

    def _toggle_excluded(self) -> None:
        if not self._selected_step_id:
            self._notice("请先选择一个压力点", error=True)
            return
        row = self._find_row(self._snapshot(), self._selected_step_id)
        action = "restore" if row and row.get("restorable") else "exclude"
        message = "压力点已恢复到队列" if row and row.get("restorable") else "压力点已排除并保留审计记录"
        self._run_action(
            lambda: self._invoke_service(action, self._selected_step_id),
            message,
        )

    def _remove_pending_locked_group(self) -> None:
        if not self._selected_step_id:
            self._notice("请先选择锁定阶跃组中的压力点", error=True)
            return
        row = self._find_row(self._snapshot(), self._selected_step_id)
        if not row or not row.get("removable_group"):
            self._notice("该阶跃组已开始执行或不满足整组移除条件", error=True)
            return
        now = time.monotonic()
        if (
            self._remove_group_confirmation_step_id != self._selected_step_id
            or now > self._remove_group_confirmation_deadline
        ):
            self._remove_group_confirmation_step_id = self._selected_step_id
            self._remove_group_confirmation_deadline = (
                now + self._REMOVE_GROUP_CONFIRMATION_SEC
            )
            if self._remove_group_button is not None:
                self._remove_group_button.configure(text="再次点击确认整组移除")
            self._notice("请在 8 秒内再次点击；仅移除未执行阶跃组，审计记录仍保留")
            return
        selected_step_id = self._selected_step_id
        self._clear_remove_group_confirmation()
        self._run_action(
            lambda: self._invoke_service(
                "remove_pending_locked_group", selected_step_id
            ),
            "未执行阶跃组已从队列移除，审计记录已保留",
        )
        self._selected_step_id = None
        self.refresh(force=True)

    def _expire_remove_group_confirmation(self, now: float) -> None:
        if (
            self._remove_group_confirmation_step_id is not None
            and float(now) > self._remove_group_confirmation_deadline
        ):
            self._clear_remove_group_confirmation()

    def _clear_remove_group_confirmation(self) -> None:
        self._remove_group_confirmation_step_id = None
        self._remove_group_confirmation_deadline = 0.0
        if self._remove_group_button is not None:
            self._remove_group_button.configure(text="移除未执行阶跃组")

    def _update_remove_group_button(self, snapshot: Dict[str, Any]) -> None:
        if self._remove_group_button is None:
            return
        row = self._find_row(snapshot, self._selected_step_id) if self._selected_step_id else None
        if (
            not row
            or not row.get("removable_group")
            or (
                self._remove_group_confirmation_step_id is not None
                and self._remove_group_confirmation_step_id != self._selected_step_id
            )
        ):
            self._clear_remove_group_confirmation()
        self._remove_group_button.configure(
            state="normal" if row and row.get("removable_group") else "disabled"
        )

    def _move(self, step_id: str, direction: int) -> None:
        self._run_action(
            lambda: self._invoke_service("move", step_id, direction),
            "压力点顺序已更新",
            select_result=True,
        )

    def _load_template(self) -> None:
        if not self._snapshot().get("can_load_template"):
            self._notice("当前运行已开始，不能替换模板；请结束后准备新运行", error=True)
            return
        if not self._blocking_dialog_is_allowed():
            self._notice("当前处于录制/自动流程或泵异常状态，不能打开文件窗口", error=True)
            return
        started = self._file_dialog.request(
            "open",
            title="打开压力序列模板",
            filetypes=[("Pressure sequence JSON", "*.json"), ("All files", "*.*")],
            initialdir=self._initial_template_dir or None,
        )
        self._notice("文件选择窗口已独立打开" if started else "已有文件选择窗口正在运行")

    def _start_new_run(self) -> None:
        self._run_action(
            lambda: self._invoke_service("start_new_run"),
            "已创建独立的新压力序列运行",
        )
        self._selected_step_id = None

    def _resume_latest_run(self) -> None:
        self._run_action(
            lambda: self._invoke_service("resume_latest_run"),
            "已显式恢复最近的其他压力序列运行",
        )
        self._selected_step_id = None

    def _quarantine_corrupt_plan(self) -> None:
        self._run_action(
            lambda: self._invoke_service("quarantine_latest_corrupt_run"),
            "已复制保存损坏计划的隔离副本；原文件未被覆盖",
        )

    def _export_template(self) -> None:
        if not self._blocking_dialog_is_allowed():
            self._notice("当前处于录制/自动流程或泵异常状态，不能打开文件窗口", error=True)
            return
        started = self._file_dialog.request(
            "save",
            title="另存压力序列模板",
            defaultextension=".json",
            filetypes=[("Pressure sequence JSON", "*.json")],
            initialdir=self._initial_template_dir or None,
        )
        self._notice("文件选择窗口已独立打开" if started else "已有文件选择窗口正在运行")

    def _load_template_from_path(self) -> None:
        path = str(self._template_path_var.get() or "").strip()
        if not path:
            self._notice("请先输入模板 JSON 路径", error=True)
            return
        self._run_action(
            lambda: self._invoke_service("load_template", path),
            "模板已载入当前空计划",
        )

    def _poll_file_dialog(self) -> None:
        poll = getattr(self._file_dialog, "poll", None)
        if not callable(poll):
            return
        result = poll()
        if not result:
            return
        if not isinstance(result, dict):
            self._notice("文件窗口返回了无效结果", error=True)
            return
        if not bool(result.get("ok")):
            self._notice(f"文件窗口失败: {result.get('error', 'unknown error')}", error=True)
            return
        path = str(result.get("path") or "").strip()
        if not path:
            self._notice("已取消文件选择")
            return
        if self._template_path_var is not None:
            self._template_path_var.set(path)
        if str(result.get("mode")) == "save":
            self._run_action(
                lambda: self._invoke_service(
                    "export_template", path, Path(path).stem
                ),
                "模板副本已保存",
            )
        else:
            self._run_action(
                lambda: self._invoke_service("load_template", path),
                "模板已载入当前空计划",
            )

    def _confirm_plan(self) -> None:
        valid, edit_payload = self._collect_selected_edit_payload()
        if not valid:
            return
        snapshot = self._snapshot()
        if int(snapshot.get("active_step_count", 0)) <= 0:
            self._notice("当前没有可执行压力点", error=True)
            return
        if self.command_submitter is not None:
            try:
                entered_result = self._invoke_service(
                    "confirm_plan",
                    edit_payload=edit_payload,
                )
            except Exception as exc:
                self._notice(str(exc), error=True)
                return
            if self._track_submission(
                entered_result,
                "计划预览请求已处理",
                action="confirm_plan",
                success_callback=self._handle_preview_result,
            ):
                return
            self._handle_preview_result(bool(entered_result))
            return
        if edit_payload is not None:
            step_id = str(edit_payload.pop("step_id"))
            try:
                self._invoke_service("update", step_id, **edit_payload)
            except Exception as exc:
                self._notice(str(exc), error=True)
                return
        self._flush_service()
        try:
            entered_result = self.request_preview()
        except Exception as exc:
            self._notice(str(exc), error=True)
            return
        if self._track_submission(
            entered_result,
            "计划预览请求已处理",
            action="request_preview",
            success_callback=self._handle_preview_result,
        ):
            return
        self._handle_preview_result(bool(entered_result))

    def _handle_preview_result(self, entered: Any) -> None:
        entered = bool(entered)
        if entered:
            self._notice("计划已提交预览；请在主界面确认后启动")
            self.hide()
        else:
            self._notice("当前主程序状态不允许进入压力序列预览", error=True)

    def _require_selection_action(
        self,
        action: Callable[[str], Any],
        message: str,
        *,
        select_result: bool = False,
    ) -> None:
        selected_step_id = self._selected_step_id
        if not selected_step_id:
            self._notice("请先选择一个压力点", error=True)
            return
        self._run_action(
            lambda: action(selected_step_id),
            message,
            select_result=select_result,
        )

    def _run_action(
        self,
        action: Callable[[], Any],
        success_message: str,
        *,
        select_result: bool = False,
    ) -> None:
        try:
            result = action()
        except Exception as exc:
            self._notice(str(exc), error=True)
            return
        if self._track_submission(
            result,
            success_message,
            select_result=select_result,
        ):
            return
        if select_result and getattr(result, "step_id", None):
            self._selected_step_id = str(result.step_id)
        self._notice(success_message)
        self.refresh(force=True)

    def _snapshot(self) -> Dict[str, Any]:
        if self.snapshot_provider is None:
            return dict(self.service.snapshot() or {})
        return dict(self.snapshot_provider() or {})

    def _invoke_service(self, action: str, *args: Any, **kwargs: Any) -> Any:
        if self.command_submitter is not None:
            action_id = str(action)
            if action_id in self._pending_action_ids:
                raise RuntimeError(f"操作仍在等待主循环处理，请勿重复点击: {action_id}")
            result = self.command_submitter(action_id, *args, **kwargs)
            command_id = getattr(result, "command_id", None)
            if bool(getattr(result, "accepted", False)) and command_id is not None:
                command_number = int(command_id)
                self._submitted_action_by_id[command_number] = action_id
                self._pending_action_ids[action_id] = command_number
            return result
        callback = getattr(self.service, str(action), None)
        if not callable(callback):
            raise RuntimeError(f"pressure editor action unavailable: {action}")
        return callback(*args, **kwargs)

    def _track_submission(
        self,
        result: Any,
        success_message: str,
        *,
        action: Optional[str] = None,
        select_result: bool = False,
        success_callback: Optional[Callable[[Any], None]] = None,
    ) -> bool:
        if not hasattr(result, "accepted") or not hasattr(result, "command_id"):
            return False
        if not bool(getattr(result, "accepted", False)):
            reason = str(getattr(result, "reason", "rejected") or "rejected")
            self._notice(f"UI 请求未入队: {reason}", error=True)
            return True
        command_id = getattr(result, "command_id", None)
        if command_id is None:
            self._notice("UI 请求未获得命令编号", error=True)
            return True
        command_number = int(command_id)
        if action:
            existing = self._pending_action_ids.get(str(action))
            if existing is not None and existing != command_number:
                self._notice(f"操作仍在等待主循环处理，请勿重复点击: {action}", error=True)
                return True
            self._submitted_action_by_id[command_number] = str(action)
            self._pending_action_ids[str(action)] = command_number
        self._pending_commands[command_number] = {
            "success_message": str(success_message),
            "select_result": bool(select_result),
            "success_callback": success_callback,
        }
        self._notice(f"请求已排队：{success_message}")
        return True

    def _poll_command_outcomes(self) -> None:
        if self.command_outcome_provider is None:
            return
        try:
            outcomes = list(self.command_outcome_provider() or [])
        except Exception as exc:
            self._notice(f"UI 命令结果读取失败: {exc}", error=True)
            return
        for outcome in outcomes:
            command_id = int(getattr(outcome, "command_id", -1))
            pending = self._pending_commands.pop(command_id, None)
            action_id = self._submitted_action_by_id.pop(command_id, None)
            if action_id is not None and self._pending_action_ids.get(action_id) == command_id:
                self._pending_action_ids.pop(action_id, None)
            if not bool(getattr(outcome, "succeeded", False)):
                self._notice(
                    f"UI 命令执行失败: {getattr(outcome, 'error', 'unknown error')}",
                    error=True,
                )
                continue
            capture_error = str(getattr(outcome, "error", "") or "")
            if capture_error:
                self._notice(
                    f"UI 命令已执行，但结果回传不可用: {capture_error}",
                    error=True,
                )
                continue
            result = getattr(outcome, "result", None)
            if pending is None:
                continue
            callback = pending.get("success_callback")
            if callable(callback):
                callback(result)
            else:
                result_step_id = getattr(result, "step_id", None)
                if pending.get("select_result") and result_step_id:
                    self._selected_step_id = str(result_step_id)
                self._notice(str(pending.get("success_message") or "操作已完成"))
                self.refresh(force=True)

    def _notice(self, message: str, *, error: bool = False) -> None:
        text = str(message or "")
        if self._status_var is not None:
            self._status_var.set(("ERROR: " if error else "") + text)
        if self.notice_callback is not None:
            try:
                self.notice_callback(text)
            except Exception:
                pass

    def _flush_service(self) -> None:
        if self.command_submitter is None:
            flush = getattr(self.service, "flush", None)
        else:
            flush = lambda: self._invoke_service("flush")
        if not callable(flush):
            return
        try:
            result = flush()
        except Exception as exc:
            self._notice(f"压力序列派生文件刷新失败: {exc}", error=True)
            return
        self._track_submission(result, "压力序列派生文件已刷新")

    def _position_next_to_main(self) -> None:
        if self.anchor_provider is None or self._root is None:
            return
        try:
            anchor = self.anchor_provider()
            x, y, width, _height = [int(value) for value in anchor]
            desired_x = x + width + 8
            desired_y = max(0, y)
            screen_width = int(self._root.winfo_screenwidth())
            screen_height = int(self._root.winfo_screenheight())
            editor_width = min(
                self._window_width,
                max(320, screen_width - self._SCREEN_MARGIN_X),
            )
            editor_height = min(
                self._window_height,
                max(640, screen_height - self._SCREEN_MARGIN_Y),
            )
            if desired_x + editor_width > screen_width:
                left_candidate = x - editor_width - 8
                desired_x = (
                    left_candidate
                    if left_candidate >= 0
                    else max(0, screen_width - editor_width - 8)
                )
            desired_y = min(desired_y, max(0, screen_height - editor_height - 40))
            self._root.geometry(
                f"{editor_width}x{editor_height}+{desired_x}+{desired_y}"
            )
        except Exception:
            pass

    def _blocking_dialog_is_allowed(self) -> bool:
        if self.blocking_dialog_allowed is None:
            return True
        try:
            return bool(self.blocking_dialog_allowed())
        except Exception:
            return False

    @staticmethod
    def _find_row(snapshot: Dict[str, Any], step_id: str) -> Optional[Dict[str, Any]]:
        for row in list(snapshot.get("rows") or []):
            if str(row.get("step_id")) == str(step_id):
                return row
        return None

    @staticmethod
    def _snapshot_signature(snapshot: Dict[str, Any]) -> tuple[Any, ...]:
        rows = []
        for row in list(snapshot.get("rows") or []):
            rows.append(
                (
                    row.get("step_id"),
                    row.get("status"),
                    row.get("target_oil_mbar"),
                    row.get("target_water_mbar"),
                    row.get("note"),
                    row.get("completion_policy"),
                    row.get("condition_duration_sec"),
                    row.get("requires_operator_confirmation"),
                )
            )
        return (
            snapshot.get("plan_id"),
            snapshot.get("builder_mode"),
            snapshot.get("basis_confirmed"),
            snapshot.get("auto_advance_enabled"),
            snapshot.get("manual_priming_confirmed"),
            tuple(rows),
            repr(snapshot.get("safety_limits", {})),
        )
