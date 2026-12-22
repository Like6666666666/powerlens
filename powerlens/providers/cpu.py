"""CPU：使用率、逐核负载、频率、负载均值、温度与型号。"""
from __future__ import annotations

import os
import platform
from functools import lru_cache

import psutil

from .. import platforms as pf


@lru_cache(maxsize=1)
def cpu_model() -> str:
    plat = pf.current()
    if plat == pf.LINUX or plat == pf.ANDROID or plat == pf.HARMONYOS:
        raw = pf.read_text("/proc/cpuinfo") or ""
        for line in raw.splitlines():
            if line.lower().startswith(("model name", "hardware", "processor\t: 0")):
                if ":" in line:
                    value = line.split(":", 1)[1].strip()
                    if value and not value.isdigit():
                        return value
    if plat == pf.MACOS:
        out = pf.run(["sysctl", "-n", "machdep.cpu.brand_string"])
        if out:
            return out.strip()
    if plat == pf.WINDOWS:
        return platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER", "CPU")
    return platform.processor() or "CPU"


def _load_avg() -> list[float] | None:
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except (OSError, AttributeError):
        return None


def read(ctx: dict) -> dict:
    per_core = psutil.cpu_percent(interval=None, percpu=True) or []
    total = round(sum(per_core) / len(per_core), 1) if per_core else psutil.cpu_percent(interval=None)

    freq = None
    try:
        f = psutil.cpu_freq()
        if f:
            freq = {"current": round(f.current, 0), "max": round(f.max, 0) if f.max else None}
    except (OSError, NotImplementedError, AttributeError):
        freq = None

    temp = None
    try:
        groups = psutil.sensors_temperatures() or {}
        for key in ("coretemp", "k10temp", "cpu_thermal", "soc_thermal", "acpitz", "cpu-thermal"):
            if key in groups and groups[key]:
                temp = round(max(x.current for x in groups[key]), 1)
                break
        if temp is None:
            for entries in groups.values():
                if entries:
                    temp = round(max(x.current for x in entries), 1)
                    break
    except (OSError, AttributeError):
        temp = None

    threads = psutil.cpu_count(logical=True) or len(per_core) or 1
    cores = psutil.cpu_count(logical=False) or threads

    return {
        "percent": total,
        "per_core": [round(v, 1) for v in per_core],
        "cores": cores,
        "threads": threads,
        "freq_mhz": freq["current"] if freq else None,
        "freq_max_mhz": freq["max"] if freq else None,
        "load": _load_avg(),
        "temp_c": temp,
        "model": cpu_model(),
    }
