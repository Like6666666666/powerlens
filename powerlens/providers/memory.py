"""内存与交换分区。"""
from __future__ import annotations

import psutil

GB = 1024 ** 3


def read(ctx: dict) -> dict:
    vm = psutil.virtual_memory()
    data = {
        "total_gb": round(vm.total / GB, 2),
        "used_gb": round((vm.total - vm.available) / GB, 2),
        "available_gb": round(vm.available / GB, 2),
        "percent": round(vm.percent, 1),
        "swap_percent": 0.0,
        "swap_used_gb": 0.0,
        "swap_total_gb": 0.0,
    }
    try:
        sw = psutil.swap_memory()
        data.update(
            swap_percent=round(sw.percent, 1),
            swap_used_gb=round(sw.used / GB, 2),
            swap_total_gb=round(sw.total / GB, 2),
        )
    except (OSError, AttributeError):
        pass
    return data
