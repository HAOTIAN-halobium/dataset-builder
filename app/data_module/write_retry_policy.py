# -*- coding: utf-8 -*-

from __future__ import annotations

import time


class WriteRetryPolicyError(RuntimeError):
    """Raised when a supplied write retry policy is invalid."""


class InteractiveConsoleWriteRetryPolicy:
    def __init__(self, *, input_func=input, output_func=print):
        self._input = input_func
        self._output = output_func

    def handle_permission_error(
        self,
        *,
        error,
        target_path,
        writer_label,
        attempt_no,
    ):
        self._output(f"\n[{writer_label} 🛑] 致命错误：写入被拒绝！(Errno 13)")
        self._output(f"👉 请检查是否在 Excel 中打开了 {target_path}。")
        self._input("👉 【关闭该文件后，请按 Enter 键重试写入】...")
        return True


class FailFastWriteRetryPolicy:
    def handle_permission_error(
        self,
        *,
        error,
        target_path,
        writer_label,
        attempt_no,
    ):
        return False


class BoundedWriteRetryPolicy:
    def __init__(self, max_attempts=3, sleep_sec=0.0):
        self.max_attempts = max(1, int(max_attempts))
        self.sleep_sec = max(0.0, float(sleep_sec))

    def handle_permission_error(
        self,
        *,
        error,
        target_path,
        writer_label,
        attempt_no,
    ):
        if attempt_no >= self.max_attempts:
            return False
        if self.sleep_sec > 0:
            time.sleep(self.sleep_sec)
        return True


def resolve_write_retry_policy(policy=None):
    if policy is None:
        return InteractiveConsoleWriteRetryPolicy()
    if not hasattr(policy, "handle_permission_error"):
        raise WriteRetryPolicyError(
            "Write retry policy must provide handle_permission_error(...)."
        )
    return policy


def append_csv_row_with_retry(
    target_path,
    row_data,
    *,
    retry_policy=None,
    writer_label="Writer",
    open_fn=open,
):
    retry_policy = resolve_write_retry_policy(retry_policy)
    attempt_no = 0
    while True:
        try:
            with open_fn(target_path, mode="a", newline="", encoding="utf-8") as handle:
                import csv

                writer = csv.writer(handle)
                writer.writerow(row_data)
            return True
        except PermissionError as exc:
            attempt_no += 1
            should_retry = bool(
                retry_policy.handle_permission_error(
                    error=exc,
                    target_path=target_path,
                    writer_label=writer_label,
                    attempt_no=attempt_no,
                )
            )
            if not should_retry:
                raise
