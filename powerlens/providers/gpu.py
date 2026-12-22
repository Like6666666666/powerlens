"""GPU：NVIDIA(nvidia-smi) 优先，macOS 走 system_profiler，其余标记为不可用。

GPU 读取普遍昂贵（子进程 / 系统 API），因此按固定 TTL 缓存，避免每秒 fork。
"""
from __future__ import annotations

import time

import psutil

from .. import platforms as pf

_TTL = 5.0
_cache = {"t": 0.0, "data": None}


def _nvidia() -> dict | None:
    if not pf.has_binary("nvidia-smi"):
        return None
    fields = "name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw"
    out = pf.run(
        [
            "nvidia-smi",
            f"--query-gpu={fields}",
            "--format=csv,noheader,nounits",
        ],
        timeout=2.5,
    )
    if not out:
        return None
    gpus = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 6:
            continue
        try:
            gpus.append(
                {
                    "name": parts[0],
                    "util_percent": float(parts[1]),
                    "mem_used_mb": float(parts[2]),
                    "mem_total_mb": float(parts[3]),
                    "temp_c": float(parts[4]),
                    "power_w": None if parts[5] in ("[N/A]", "N/A") else float(parts[5]),
                }
            )
        except ValueError:
            continue
    if not gpus:
        return None
    return {"available": True, "source": "nvidia-smi", "gpus": gpus}


def _macos() -> dict | None:
    out = pf.run(["system_profiler", "SPDisplaysDataType", "-json"], timeout=8.0)
    if not out:
        return None
    try:
        import json

        payload = json.loads(out)
    except ValueError:
        return None
    items = payload.get("SPDisplaysDataType") or []
    gpus = []
    for item in items:
        gpus.append(
            {
                "name": item.get("sppci_model") or item.get("_name") or "GPU",
                "util_percent": None,
                "mem_used_mb": None,
                "mem_total_mb": None,
                "temp_c": None,
                "power_w": None,
                "vram": item.get("spdisplays_vram") or item.get("spdisplays_vram_shared"),
            }
        )
    if not gpus:
        return None
    # macOS 不通过公开接口暴露 GPU 利用率，宁可留空也不瞎猜
    return {"available": True, "source": "system_profiler", "gpus": gpus, "note": "macOS 未开放 GPU 利用率接口"}


def read(ctx: dict) -> dict:
    now = time.monotonic()
    if _cache["data"] is not None and now - _cache["t"] < _TTL:
        return _cache["data"]

    data = None
    plat = pf.current()
    try:
        data = _nvidia()
        if data is None and plat == pf.MACOS:
            data = _macos()
    except Exception:  # noqa: BLE001 - 任何 GPU 读取失败都不应影响主循环
        data = None

    if data is None:
        data = {"available": False, "source": None, "gpus": [], "note": "未检测到可读取的 GPU 接口"}

    data["processes"] = _gpu_processes()
    _cache.update(t=now, data=data)
    return data


def _gpu_processes() -> list[dict]:
    if not pf.has_binary("nvidia-smi"):
        return []
    out = pf.run(
        ["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader,nounits"],
        timeout=2.5,
    )
    if not out:
        return []
    result = []
    for line in out.strip().splitlines()[:5]:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3:
            result.append({"pid": parts[0], "name": parts[1].split("/")[-1], "mem_mb": parts[2]})
    return result
