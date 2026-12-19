from __future__ import annotations

import sys
import time
from typing import Callable, Iterable


def print_warm_up_status(message_type: str, message: str) -> None:
    text = str(message or "")
    if not text:
        return
    if message_type == "countdown":
        sys.stdout.write(f"\r{text}")
        sys.stdout.flush()
        return
    if message_type == "clear_countdown":
        sys.stdout.write("\n")
        sys.stdout.flush()
        return
    print(text)


def run_standard_warm_up(
    *,
    channel_names: Iterable[str],
    set_pressure: Callable[[str, float], None],
    get_pressure: Callable[[str], float],
    emergency_stop_all: Callable[[], None],
    duration_minutes: float = 10,
    idle_pressure: float = 20.0,
    status_callback: Callable[[str, str], None] | None = None,
    sleep_func: Callable[[float], None] = time.sleep,
    time_func: Callable[[], float] = time.time,
) -> bool:
    emit = status_callback or print_warm_up_status
    ordered_names = [str(name) for name in channel_names]

    emit("info", f"[Pump] 开始 {duration_minutes} 分钟空载预热...")
    try:
        # Nonzero commands must also be protected by finally; failure at any step immediately triggers an attempt to zero all channels.
        for logical_name in ordered_names:
            set_pressure(logical_name, idle_pressure)

        total_sec = int(float(duration_minutes) * 60)
        start_time = time_func()

        emit("info", "[Pump 🔍] 正在校验硬件响应 (等待气压爬升)...")
        sleep_func(3)

        for i in range(total_sec):
            current_time = time_func()
            elapsed = int(current_time - start_time)
            remains = total_sec - elapsed

            if remains <= 0:
                break

            if i % 5 == 0:
                all_dead = True
                for logical_name in ordered_names:
                    if get_pressure(logical_name) > 2.0:
                        all_dead = False
                        break
                if all_dead and elapsed >= 5:
                    emit("clear_countdown", "")
                    emit("error", "[Pump 🛑] 致命错误：预热中止！硬件无响应！")
                    emit("error", ">> 系统检测到下发指令后，实际物理压力毫无变化。")
                    emit(
                        "error",
                        ">> 💡 请检查：\n   1. 压力泵前面板的金属拨杆开关是否处于开启状态？\n   2. 仪器是否处于 Paused 锁定状态？\n   3. 主气源阀门是否打开？",
                    )
                    return False

            mins, secs = divmod(remains, 60)
            emit("countdown", f"⏳ 剩余预热时间: {mins:02d}:{secs:02d}")
            sleep_func(1)

        emit("clear_countdown", "")
        return True
    except KeyboardInterrupt:
        emit("clear_countdown", "")
        emit("warning", "[Pump] ⚠️ 预热被人工中断 (Ctrl+C)！")
        return False
    finally:
        # Safety actions must not depend on log or UI callbacks: zero pressure first, then issue best-effort notifications.
        try:
            emergency_stop_all()
        finally:
            try:
                emit("info", "[Pump] 归零命令已下发，等待双通道实压确认。")
            except Exception:
                pass
