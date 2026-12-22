"""进程：总计 + CPU/内存 Top N。

注意 psutil 的 cpu_percent 需要两次采样，首次读数恒为 0；
本模块每个采样周期都遍历一次全部进程，第一拍之后即为有效增量。
"""
from __future__ import annotations

import psutil

TOP_N = 8


def read(ctx: dict) -> dict:
    procs = []
    total = 0
    try:
        for proc in psutil.process_iter(
            ["pid", "name", "cpu_percent", "memory_percent", "memory_info", "username", "status"]
        ):
            total += 1
            try:
                info = proc.info
                procs.append(
                    {
                        "pid": info["pid"],
                        "name": info["name"] or "?",
                        "cpu": round(info["cpu_percent"] or 0.0, 1),
                        "mem": round(info["memory_percent"] or 0.0, 1),
                        "rss_mb": round((info["memory_info"].rss if info["memory_info"] else 0) / 1024 / 1024, 1),
                        "user": (info["username"] or "").split("\\")[-1][:16],
                    }
                )
            except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError, AttributeError):
                continue
    except (psutil.Error, OSError):
        pass

    by_cpu = sorted(procs, key=lambda p: p["cpu"], reverse=True)[:TOP_N]
    by_mem = sorted(procs, key=lambda p: p["rss_mb"], reverse=True)[:TOP_N]
    return {"count": total, "top_cpu": by_cpu, "top_mem": by_mem}
