"""温度、风扇与热区（依赖平台传感器，读不到即返回空）。"""
from __future__ import annotations

import psutil

from .. import platforms as pf


def read(ctx: dict) -> dict:
    data = {"temps": [], "fans": [], "max_temp_c": None}
    if pf.current() == pf.MACOS:
        # 公开接口下 macOS 只有 SMC 私有读数；powermetrics 需要 root 且开销大
        return data

    try:
        groups = psutil.sensors_temperatures() or {}
    except (OSError, AttributeError):
        groups = {}
    for group, entries in groups.items():
        for entry in entries or []:
            if entry.current is None:
                continue
            data["temps"].append(
                {
                    "group": group,
                    "label": entry.label or group,
                    "current": round(entry.current, 1),
                    "high": entry.high,
                    "critical": entry.critical,
                }
            )
    if data["temps"]:
        data["temps"].sort(key=lambda x: -x["current"])
        data["max_temp_c"] = data["temps"][0]["current"]

    try:
        fans = psutil.sensors_fans() or {}
    except (OSError, AttributeError):
        fans = {}
    for group, entries in fans.items():
        for entry in entries or []:
            data["fans"].append({"group": group, "label": entry.label or group, "rpm": entry.current})
    return data
