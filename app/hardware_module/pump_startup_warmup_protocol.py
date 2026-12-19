# -*- coding: utf-8 -*-

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Literal

from hardware_module.pump_contract import supports_warm_up


WarmUpOutcome = Literal[
    "not_run",
    "unsupported",
    "skipped",
    "cancelled",
    "failed",
    "succeeded",
]


@dataclass
class PumpStartupWarmUpProtocol:
    warm_up_duration_minutes: float = 10.0
    warm_up_idle_pressure: float = 20.0
    zero_tolerance_mbar: float = 1.0
    zero_sampling_hz: float = 2.0
    zero_consecutive_samples: int = 10
    zero_timeout_sec: float = 180.0
    last_outcome: WarmUpOutcome = field(init=False, default="not_run")

    def run(
        self,
        pump,
        *,
        input_func=input,
        output_func=print,
        sleep_func: Callable[[float], None] = time.sleep,
        time_func: Callable[[], float] = time.monotonic,
    ) -> bool:
        self.last_outcome = "not_run"
        duration_text = f"{self.warm_up_duration_minutes:g}"
        idle_pressure_text = f"{self.warm_up_idle_pressure:g}"

        output_func("\n" + "=" * 40)
        output_func(" ♨️  硬件预热 (Warm-up) 建议")
        output_func("=" * 40)
        output_func(
            f"提示：录制高质量数据集前建议进行 {duration_text} 分钟空载预热，"
            f"默认空载压力 {idle_pressure_text} mbar，用于消除压力漂移。"
        )

        if not supports_warm_up(pump):
            output_func("[Builder] 当前压力控制器未提供预热能力，跳过预热。")
            self.last_outcome = "unsupported"
            return False

        wants_warm_up = (
            str(input_func("👉 是否现在执行预热程序？(y/n, 默认 n): ") or "")
            .strip()
            .lower()
        )
        if wants_warm_up != "y":
            output_func("[Builder] 跳过预热，直接进入后续流程。")
            self.last_outcome = "skipped"
            return False

        output_func("【极度危险警告】")
        output_func("请确认已经拔下所有接入 EP 管的压力导管！")
        output_func("预热必须在空载（排入大气）状态下进行，否则会导致流体倒灌或喷溅！")
        confirm = str(input_func("👉 导管是否已全部拔出？(Y/N): ") or "").strip().upper()
        if confirm != "Y":
            output_func("[Builder] ❌ 预热已取消，请在拔出导管后再试。")
            self.last_outcome = "cancelled"
            return False

        def status_callback(message_type, message):
            if message_type == "clear_countdown":
                return
            output_func(str(message))

        try:
            warm_up_completed = bool(
                pump.warm_up(
                    duration_minutes=self.warm_up_duration_minutes,
                    idle_pressure=self.warm_up_idle_pressure,
                    status_callback=status_callback,
                )
            )
        except KeyboardInterrupt:
            self._fail_closed(pump, output_func, "预热被人工中断，禁止进入采集流程。")
            return False
        except Exception as exc:
            self._fail_closed(pump, output_func, f"预热执行异常：{exc}")
            return False

        if not warm_up_completed:
            self._fail_closed(pump, output_func, "预热未成功完成，禁止进入采集流程。")
            return False

        if not self._wait_for_zero_convergence(
            pump,
            output_func=output_func,
            sleep_func=sleep_func,
            time_func=time_func,
        ):
            self.last_outcome = "failed"
            return False

        self.last_outcome = "succeeded"
        output_func("[Pump] ✅ 双通道实压已确认归零，可以将导管插回 EP 管。")
        return True

    def _wait_for_zero_convergence(
        self,
        pump,
        *,
        output_func: Callable[[str], None],
        sleep_func: Callable[[float], None],
        time_func: Callable[[], float],
    ) -> bool:
        tolerance = max(0.0, float(self.zero_tolerance_mbar))
        required = max(1, int(self.zero_consecutive_samples))
        interval = 1.0 / max(0.1, float(self.zero_sampling_hz))
        deadline = time_func() + max(0.0, float(self.zero_timeout_sec))
        consecutive = 0
        last_readbacks = {"oil": float("nan"), "water": float("nan")}

        self._safe_output(
            output_func,
            "[Pump] 正在确认归零："
            f"双通道需连续 {required} 个样本处于 ±{tolerance:g} mbar。",
        )
        try:
            while True:
                if time_func() >= deadline:
                    self._fail_closed(
                        pump,
                        output_func,
                        "归零确认超时："
                        f"O={last_readbacks['oil']:.1f}, "
                        f"W={last_readbacks['water']:.1f} mbar。",
                    )
                    return False

                last_readbacks = {
                    "oil": float(pump.get_pressure("oil")),
                    "water": float(pump.get_pressure("water")),
                }

                # Recheck the deadline after readback; a late sample must not complete a successful streak.
                now = time_func()
                if now >= deadline:
                    self._fail_closed(
                        pump,
                        output_func,
                        "归零确认超时："
                        f"O={last_readbacks['oil']:.1f}, "
                        f"W={last_readbacks['water']:.1f} mbar。",
                    )
                    return False

                if all(abs(value) <= tolerance for value in last_readbacks.values()):
                    consecutive += 1
                    if consecutive >= required:
                        return True
                else:
                    consecutive = 0

                remaining = deadline - now
                sleep_func(min(interval, max(0.0, remaining)))
        except KeyboardInterrupt:
            self._fail_closed(pump, output_func, "归零确认被人工中断，禁止进入采集流程。")
            return False
        except Exception as exc:
            self._fail_closed(pump, output_func, f"归零确认异常：{exc}")
            return False

    def _fail_closed(self, pump, output_func: Callable[[str], None], reason: str) -> None:
        self.last_outcome = "failed"
        stopper = getattr(pump, "emergency_stop_all", None)
        if not callable(stopper):
            self._safe_output(output_func, f"[Pump] ❌ {reason}")
            self._safe_output(
                output_func,
                "[Pump] ❌ 控制器没有全通道归零能力，请人工确认泵状态。",
            )
            return
        try:
            stopper()
            stop_message = "[Pump] 已再次下发全通道归零命令。"
        except Exception as exc:
            stop_message = f"[Pump] ❌ 再次归零失败，请立即人工处置：{exc}"
        self._safe_output(output_func, f"[Pump] ❌ {reason}")
        self._safe_output(output_func, stop_message)

    @staticmethod
    def _safe_output(output_func: Callable[[str], None], message: str) -> None:
        try:
            output_func(str(message))
        except Exception:
            pass
