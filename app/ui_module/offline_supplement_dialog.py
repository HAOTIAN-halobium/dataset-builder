"""Replaceable Tk presentation for ordinary/offline-supplement intent."""

from __future__ import annotations

from data_module.offline_supplement_contract import OfflineSupplementContext


def choose_offline_supplement_context(
    offline_source_path,
    *,
    service=None,
    terminal_fallback=True,
):
    """Return ordinary/formal context, or ``None`` when the operator cancels."""

    if service is None:
        from data_module.offline_supplement_service import OfflineSupplementService

        service = OfflineSupplementService()
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk

        root = tk.Tk()
        root.withdraw()
        choice = messagebox.askyesnocancel(
            "离线分析用途",
            "是否将本次分析作为正式离线补录？\n\n"
            "是：选择一个精确实时数据点并建立可追溯补录候选。\n"
            "否：普通离线分析（默认，不修改实时数据集）。",
            parent=root,
        )
        if choice is None:
            root.destroy()
            return None
        if choice is False:
            root.destroy()
            return OfflineSupplementContext.ordinary()
        dataset_root = filedialog.askdirectory(
            title="选择需要补录的实时数据集根目录",
            parent=root,
        )
        if not dataset_root:
            root.destroy()
            return None
        targets = service.discover_live_points(dataset_root)
        selected = _select_exact_target(root, targets, tk, ttk)
        if selected is None:
            root.destroy()
            return None
        confirmed = messagebox.askyesno(
            "最终确认补录目标",
            f"实时数据集：{selected.dataset_root}\n"
            f"运行：{selected.run_id}\n点：{selected.point_id}\n序号：{selected.seq_id}\n"
            f"压力：O {selected.oil_before_mbar} -> {selected.oil_after_mbar} mbar，"
            f"W {selected.water_before_mbar} -> {selected.water_after_mbar} mbar\n\n"
            "确认后才会开始离线分析；分析先独立落盘，随后再尝试安全链接。",
            parent=root,
        )
        root.destroy()
        if not confirmed:
            return None
        return service.confirm_context(
            dataset_root=selected.dataset_root,
            run_id=selected.run_id,
            point_id=selected.point_id,
            seq_id=selected.seq_id,
            offline_source_path=offline_source_path,
            operator_confirmed=True,
        )
    except Exception as exc:
        if not terminal_fallback:
            raise
        print(f"[Offline supplement] GUI unavailable: {exc}")
        return _terminal_choice(offline_source_path, service)


def _select_exact_target(root, targets, tk, ttk):
    window = tk.Toplevel(root)
    window.title("选择精确实时数据点")
    window.geometry("1180x520")
    window.minsize(900, 420)
    columns = ("seq", "point", "transition", "state", "recipe", "supplement")
    tree = ttk.Treeview(window, columns=columns, show="headings", selectmode="browse")
    labels = {
        "seq": "SEQ",
        "point": "Point ID",
        "transition": "压力跃迁 O/W",
        "state": "生成状态",
        "recipe": "视觉卡带",
        "supplement": "当前补录",
    }
    for column in columns:
        tree.heading(column, text=labels[column])
        tree.column(column, width=150, anchor="w")
    for index, target in enumerate(targets):
        transition = (
            f"{target.oil_before_mbar}->{target.oil_after_mbar} / "
            f"{target.water_before_mbar}->{target.water_after_mbar}"
        )
        tree.insert(
            "",
            "end",
            iid=str(index),
            values=(
                target.seq_id,
                target.point_id,
                transition,
                target.generation_state_sequence,
                target.vision_recipe_sequence,
                target.existing_supplement_path,
            ),
        )
    tree.pack(fill="both", expand=True, padx=12, pady=12)
    result = {"target": None}

    def confirm():
        selection = tree.selection()
        if selection:
            result["target"] = targets[int(selection[0])]
            window.destroy()

    buttons = ttk.Frame(window)
    buttons.pack(fill="x", padx=12, pady=(0, 12))
    ttk.Button(buttons, text="取消", command=window.destroy).pack(side="right")
    ttk.Button(buttons, text="选择并继续", command=confirm).pack(side="right", padx=8)
    window.protocol("WM_DELETE_WINDOW", window.destroy)
    window.grab_set()
    root.wait_window(window)
    return result["target"]


def _terminal_choice(source_path, service):
    choice = input("离线用途：[Enter]普通分析 / S正式补录 / Q取消: ").strip().upper()
    if choice == "Q":
        return None
    if choice != "S":
        return OfflineSupplementContext.ordinary()
    dataset_root = input("请输入实时数据集根目录: ").strip().strip('"')
    targets = service.discover_live_points(dataset_root)
    for index, target in enumerate(targets, start=1):
        print(
            f"{index}. {target.seq_id} | {target.point_id} | "
            f"O {target.oil_before_mbar}->{target.oil_after_mbar} | "
            f"W {target.water_before_mbar}->{target.water_after_mbar}"
        )
    selected_index = int(input("请输入精确目标编号（0取消）: ") or "0")
    if selected_index <= 0 or selected_index > len(targets):
        return None
    selected = targets[selected_index - 1]
    if input("输入 YES 最终确认该目标: ").strip().upper() != "YES":
        return None
    return service.confirm_context(
        dataset_root=selected.dataset_root,
        run_id=selected.run_id,
        point_id=selected.point_id,
        seq_id=selected.seq_id,
        offline_source_path=source_path,
        operator_confirmed=True,
    )
