"""网络：上下行速率、累计流量、错误与丢包。"""
from __future__ import annotations

import time

import psutil


def _nice(name: str) -> bool:
    return not name.startswith(("lo", "Loopback", "docker", "veth", "br-", "virbr", "vmnet", "utun"))


def read(ctx: dict) -> dict:
    st = ctx.setdefault("net", {"t": None, "io": None})
    data = {
        "up_mbps": 0.0,
        "down_mbps": 0.0,
        "sent_gb": 0.0,
        "recv_gb": 0.0,
        "interfaces": [],
    }

    try:
        per_nic = psutil.net_io_counters(pernic=True)
    except (OSError, AttributeError):
        per_nic = {}

    total_sent = total_recv = 0
    for name, nic in per_nic.items():
        st["prev_" + name] = nic  # 供下次差值，前端目前只展示汇总
        total_sent += nic.bytes_sent
        total_recv += nic.bytes_recv

    data["sent_gb"] = round(total_sent / 1024 ** 3, 2)
    data["recv_gb"] = round(total_recv / 1024 ** 3, 2)

    try:
        io = psutil.net_io_counters()
    except (OSError, AttributeError):
        io = None

    now = time.monotonic()
    if io is not None:
        prev, prev_t = st["io"], st["t"]
        if prev is not None and prev_t is not None and now > prev_t:
            dt = now - prev_t
            data["up_mbps"] = round((io.bytes_sent - prev.bytes_sent) / dt / 1024 / 1024, 2)
            data["down_mbps"] = round((io.bytes_recv - prev.bytes_recv) / dt / 1024 / 1024, 2)
        st["io"], st["t"] = io, now

    for name, nic in per_nic.items():
        if _nice(name):
            data["interfaces"].append(
                {
                    "name": name,
                    "up_mbps": 0.0,
                    "down_mbps": 0.0,
                    "sent_gb": round(nic.bytes_sent / 1024 ** 3, 2),
                    "recv_gb": round(nic.bytes_recv / 1024 ** 3, 2),
                }
            )
    return data
