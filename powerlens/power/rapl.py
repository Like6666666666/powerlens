"""RAPL 读取器：Linux/Android 上最可靠、零权限的 CPU 封装功率来源。

数据源：/sys/class/powercap/intel-rapl:N/energy_uj（Intel 与绝大多数 AMD Zen 通用）
        以及 /sys/class/powercap/intel-rapl:N/intel-rapl:N:M/energy_uj 子域
原理：能量计数器（微焦）对时间求导即功率；计数器会回绕，需用 max_energy_range_uj 修正。
"""
from __future__ import annotations

import glob
import os
import time

from .. import platforms as pf


def _candidate_roots() -> list[str]:
    roots = [pf.rapl_root(), "/sys/class/powercap", "/sys/devices/virtual/powercap"]
    seen, out = set(), []
    for root in roots:
        real = os.path.realpath(root)
        if real in seen or not os.path.isdir(root):
            continue
        seen.add(real)
        out.append(root)
    return out


def _discover() -> list[dict]:
    domains: dict[str, dict] = {}
    for root in _candidate_roots():
        for path in glob.glob(os.path.join(root, "**", "energy_uj"), recursive=True):
            folder = os.path.dirname(path)
            base = os.path.basename(folder)
            if "rapl" not in base and "rapl" not in os.path.basename(os.path.dirname(folder)):
                continue
            name = pf.read_text(os.path.join(folder, "name")) or base
            if name in domains:
                continue
            max_range = pf.read_int(os.path.join(folder, "max_energy_range_uj")) or 2 ** 32 - 1
            domains[name] = {"name": name, "path": path, "max_range": max_range}
    return list(domains.values())


def available() -> bool:
    return bool(_discover())


class RaplReader:
    def __init__(self) -> None:
        self.domains = _discover() if pf.current() in (pf.LINUX, pf.ANDROID, pf.HARMONYOS) else []
        self._prev: dict[str, tuple[int, float]] = {}
        self._misses = 0

    @property
    def ok(self) -> bool:
        return bool(self.domains)

    def read(self) -> dict:
        """返回 {'available','package_w','domains':{name:W},'total_w'}。"""
        if not self.domains:
            return {"available": False, "package_w": None, "domains": {}, "total_w": None}

        now = time.monotonic()
        values: dict[str, float] = {}
        for dom in self.domains:
            energy = pf.read_int(dom["path"])
            if energy is None:
                continue
            prev = self._prev.get(dom["name"])
            self._prev[dom["name"]] = (energy, now)
            if prev is None:
                continue
            delta = energy - prev[0]
            if delta < 0:  # 回绕
                delta += dom["max_range"]
            dt = now - prev[1]
            if dt <= 0 or delta < 0 or delta > dom["max_range"]:
                continue
            values[dom["name"]] = round(delta / 1e6 / dt, 2)

        package = sum(v for k, v in values.items() if k.startswith("package"))
        if package == 0.0:
            package = None
        return {
            "available": bool(values),
            "package_w": package,
            "domains": values,
            "total_w": package,
        }
