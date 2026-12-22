"""功耗调度器：按保真度挑选来源，合成统一读数并累计能耗。

优先级（整机功耗）：
  1. 电池放电功率            —— 笔记本离电时最准，直接是整机输入功率
  2. RAPL 封装功率 + 模型补全 —— 台式机/接电笔记本，CPU 部分是实测
  3. 纯模型估算              —— 无任何电表时的兜底

所有分支都会输出同一结构，并带 source / confidence，前端据此显示"实测/估算"角标。
"""
from __future__ import annotations

import json
import os
import time
from datetime import date

from .. import config
from .battery import BatteryReader
from .estimator import Estimator
from .rapl import RaplReader

_SESSION_START = time.time()


class PowerManager:
    def __init__(self, interval: float = 1.0, tdp_override: float | None = None) -> None:
        self.interval = interval
        self.rapl = RaplReader()
        self.battery = BatteryReader()
        self.estimator = Estimator(tdp_override)
        self.session_wh = 0.0
        self.today_wh = 0.0
        self.lifetime_wh = 0.0
        self._today = date.today().isoformat()
        self._last_t: float | None = None
        self._last_save = 0.0
        self._state_path = os.path.join(config.state_dir(), "energy.json")
        self._load_state()

        if self.battery.ok:
            snap = self.battery.read()
            self._has_battery = bool(snap and snap.get("available"))
        else:
            self._has_battery = False

    # ---------------------------------------------------------- 对外
    def sample(self, metrics: dict) -> dict:
        now = time.monotonic()
        est = self.estimator.estimate(metrics, self._has_battery)
        rapl = self.rapl.read() if self.rapl.ok else {"available": False, "package_w": None, "domains": {}}
        battery = self.battery.read()

        reading = self._compose(est, rapl, battery)
        reading.update(self._energy(reading["total_w"], now, battery))
        reading["session_min"] = round((time.time() - _SESSION_START) / 60, 1)
        self._maybe_save()
        return reading

    # ---------------------------------------------------------- 内部
    def _compose(self, est: dict, rapl: dict, battery: dict | None) -> dict:
        breakdown = dict(est["breakdown"])
        est_total = est["total_w"]
        source, mode, confidence = "model", "estimated", 0.50
        notes: list[str] = []
        total = est_total
        cpu_measured = False

        discharging = bool(battery and battery.get("state") == "Discharging")
        batt_watts = (battery or {}).get("watts")

        if discharging and batt_watts and batt_watts > 0.5:
            total = round(float(batt_watts), 2)
            source, mode, confidence = "battery", "measured", 0.92
            notes.append("整机功率来自电池放电（电压×电流），精度最高")
            factor = total / est_total if est_total > 0 else 1.0
            breakdown = {k: round(v * factor, 2) for k, v in breakdown.items()}
            if rapl.get("package_w"):
                breakdown["cpu"] = round(float(rapl["package_w"]), 2)
                cpu_measured = True
        elif rapl.get("package_w"):
            cpu_w = float(rapl["package_w"])
            total = round(est_total - est["breakdown"]["cpu"] + cpu_w, 2)
            breakdown["cpu"] = round(cpu_w, 2)
            source, mode, confidence = "rapl", "hybrid", 0.72
            cpu_measured = True
            notes.append("CPU 封装功率为 RAPL 实测，其余部件为模型推算")
            if battery and battery.get("plugged"):
                notes.append("当前为外接供电，无法用电池反推整机功耗")
        else:
            notes.append("本机未暴露 RAPL/电池功率接口，显示的是模型估算值")

        if mode == "measured":
            # 有实测整机功率时顺便校准模型，让下次无电表场景更准
            self.estimator.calibrate(total, est_total)

        gpu_w = breakdown.get("gpu", 0.0)
        reading = {
            "total_w": round(total, 2),
            "breakdown": breakdown,
            "cpu_w": breakdown.get("cpu"),
            "gpu_w": gpu_w,
            "other_w": round(total - breakdown.get("cpu", 0) - gpu_w, 2),
            "source": source,
            "mode": mode,
            "confidence": confidence,
            "measured": mode == "measured",
            "cpu_measured": cpu_measured,
            "tdp_model": est["tdp"],
            "calibration": est["scale"],
            "note": "；".join(notes),
            "rapl": {k: v for k, v in rapl.items() if k != "domains"},
            "battery": battery,
            "battery_present": self._has_battery,
        }
        reading["runtime_min"] = self._runtime_minutes(battery, reading["total_w"])
        return reading

    def _runtime_minutes(self, battery: dict | None, total_w: float) -> float | None:
        if not battery or battery.get("state") != "Discharging":
            return None
        energy = battery.get("energy_now_wh")
        if not energy or total_w <= 0:
            return None
        return round(energy / total_w * 60, 0)

    def _energy(self, total_w: float, now: float, battery: dict | None) -> dict:
        dt = 0.0 if self._last_t is None else max(0.0, now - self._last_t)
        self._last_t = now
        if dt > 0 and dt < 60:
            wh = total_w * dt / 3600.0
            self.session_wh += wh
            self.today_wh += wh
            self.lifetime_wh += wh

        today = date.today().isoformat()
        if today != self._today:
            self._today = today
            self.today_wh = 0.0

        return {
            "session_wh": round(self.session_wh, 3),
            "today_wh": round(self.today_wh, 3),
            "lifetime_wh": round(self.lifetime_wh, 2),
            "session_cost": round(self.session_wh / 1000 * config.ELECTRICITY_PRICE, 4),
            "today_cost": round(self.today_wh / 1000 * config.ELECTRICITY_PRICE, 4),
            "energy_available": True,
        }

    # ---------------------------------------------------------- 持久化
    def _load_state(self) -> None:
        try:
            with open(self._state_path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, ValueError):
            return
        if payload.get("date") == date.today().isoformat():
            self.today_wh = float(payload.get("today_wh") or 0.0)
        self.lifetime_wh = float(payload.get("lifetime_wh") or 0.0)
        if payload.get("estimator"):
            self.estimator.load(payload["estimator"])

    def _maybe_save(self) -> None:
        now = time.monotonic()
        if now - self._last_save < 30:
            return
        self._last_save = now
        payload = {
            "date": date.today().isoformat(),
            "today_wh": round(self.today_wh, 3),
            "lifetime_wh": round(self.lifetime_wh, 3),
            "estimator": self.estimator.to_dict(),
        }
        try:
            os.makedirs(os.path.dirname(self._state_path), exist_ok=True)
            tmp = self._state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            os.replace(tmp, self._state_path)
        except OSError:
            pass
