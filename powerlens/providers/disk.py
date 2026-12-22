"""磁盘：容量占用 + 读写吞吐（差值法算速率）。"""
from __future__ import annotations

import os
import time

import psutil

GB = 1024 ** 3


def _state(ctx: dict) -> dict:
    return ctx.setdefault("disk", {"t": None, "io": None})


def read(ctx: dict) -> dict:
    st = _state(ctx)
    data = {
        "partitions": [],
        "read_mbps": 0.0,
        "write_mbps": 0.0,
        "read_iops": 0.0,
        "write_iops": 0.0,
        "total_gb": None,
        "used_gb": None,
        "percent": None,
    }

    try:
        parts = psutil.disk_partitions(all=False)
    except (OSError, AttributeError):
        parts = []

    root_dev = None
    for part in parts:
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        item = {
            "device": part.device,
            "mount": part.mountpoint,
            "total_gb": round(usage.total / GB, 1),
            "used_gb": round(usage.used / GB, 1),
            "percent": round(usage.percent, 1),
        }
        data["partitions"].append(item)
        if root_dev is None:
            root_dev = item

    if root_dev is None:
        try:
            usage = psutil.disk_usage(os.path.abspath(os.sep))
            data.update(
                total_gb=round(usage.total / GB, 1),
                used_gb=round(usage.used / GB, 1),
                percent=round(usage.percent, 1),
            )
        except OSError:
            pass
    else:
        data.update(
            total_gb=root_dev["total_gb"],
            used_gb=root_dev["used_gb"],
            percent=root_dev["percent"],
        )

    try:
        io = psutil.disk_io_counters()
    except (OSError, AttributeError):
        io = None

    now = time.monotonic()
    if io is not None:
        prev, prev_t = st["io"], st["t"]
        if prev is not None and prev_t is not None and now > prev_t:
            dt = now - prev_t
            data["read_mbps"] = round((io.read_bytes - prev.read_bytes) / dt / 1024 / 1024, 2)
            data["write_mbps"] = round((io.write_bytes - prev.write_bytes) / dt / 1024 / 1024, 2)
            data["read_iops"] = round((io.read_count - prev.read_count) / dt, 0)
            data["write_iops"] = round((io.write_count - prev.write_count) / dt, 0)
        st["io"], st["t"] = io, now
    return data
