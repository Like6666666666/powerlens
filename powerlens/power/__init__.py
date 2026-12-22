"""PowerLens 功耗子系统。

三级保真度（fidelity）：
  measured   —— 直接读取硬件电表/电池放电功率/系统计数器，误差通常在 ±5%
  hybrid     —— CPU 封装功率实测 + 其余部件模型推算
  estimated  —— 纯模型推算（TDP × 活动因子 + 部件基线），误差 ±25~40%

设计原则：任何平台都先尝试"实测"，拿不到就逐级降级，并在数据里如实标注
source / confidence，绝不用估算值冒充实测值。
"""
from __future__ import annotations

from .manager import PowerManager
from .rapl import RaplReader, available as rapl_available
from .battery import BatteryReader, available as battery_available

FIDELITY_LABELS = {
    "measured": "实测",
    "hybrid": "半实测（CPU 封装实测 + 模型推算）",
    "estimated": "模型估算",
}


def describe_fidelity() -> str:
    if rapl_available():
        return "hybrid"
    if battery_available():
        return "measured"
    return "estimated"


__all__ = [
    "PowerManager",
    "RaplReader",
    "BatteryReader",
    "rapl_available",
    "battery_available",
    "describe_fidelity",
    "FIDELITY_LABELS",
]
