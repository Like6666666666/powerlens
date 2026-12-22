"""采集器：单线程按固定节拍采样，产出一份完整快照，并维护历史环形缓冲。

单线程的好处：所有 provider 共享同一个 prev 状态，差值计算的 dt 一致，
不会出现"CPU 用 1s 窗口、磁盘用 3s 窗口"导致曲线错位的问题。
"""
from __future__ import annotations

import platform as _platform
import socket
import threading
import time
from collections import deque
from datetime import datetime, timezone

import psutil

from . import __version__, config, platforms as pf
from .power import PowerManager
from .providers import PROVIDERS


class Collector:
    def __init__(self, interval: float = 1.0, history: int = 1800) -> None:
        self.interval = interval
        self._interval_lock = threading.Lock()
        self.ctx: dict = {}
        self.power = PowerManager(interval, config.TDP_OVERRIDE)
        self.history: deque = deque(maxlen=history)
        self.latest: dict | None = None
        self.sample_count = 0
        self._subscribers: list = []
        self._sub_lock = threading.Lock()
        self._stop = threading.Event()
        self.started_at = time.time()
        psutil.cpu_percent(interval=None)  # 预热点，避免首帧恒为 0

    # ------------------------------------------------------------ 订阅
    def subscribe(self):
        q: deque = deque(maxlen=8)
        with self._sub_lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q) -> None:
        with self._sub_lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    # ------------------------------------------------------------ 采样
    def sample_once(self) -> dict:
        payload: dict = {}

        for provider in PROVIDERS:
            name = provider.__name__.rsplit(".", 1)[-1]
            try:
                payload[name] = provider.read(self.ctx)
            except Exception as exc:  # noqa: BLE001 - 单个指标失败不影响整体
                payload[name] = {"error": f"{type(exc).__name__}: {exc}"}

        try:
            payload["power"] = self.power.sample(payload)
        except Exception as exc:  # noqa: BLE001
            payload["power"] = {
                "total_w": 0.0,
                "mode": "unavailable",
                "source": "none",
                "confidence": 0.0,
                "note": f"功耗模块异常：{exc}",
                "breakdown": {},
                "battery": None,
            }

        now = time.time()
        payload["ts"] = int(now * 1000)
        payload["iso"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        payload["uptime_s"] = round(now - psutil.boot_time(), 0)
        payload["agent_uptime_s"] = round(now - self.started_at, 0)
        payload["host"] = {
            "name": socket.gethostname(),
            "platform": pf.label(),
            "platform_id": pf.current(),
            "release": _platform.release(),
            "machine": _platform.machine(),
            "version": config.VERSION,
        }

        self.latest = payload
        self.sample_count += 1
        self.history.append(
            {
                "ts": payload["ts"],
                "cpu": payload.get("cpu", {}).get("percent"),
                "mem": payload.get("memory", {}).get("percent"),
                "power": payload.get("power", {}).get("total_w"),
                "gpu": _gpu_util(payload.get("gpu", {})),
                "temp": payload.get("cpu", {}).get("temp_c"),
                "net_down": payload.get("network", {}).get("down_mbps"),
                "net_up": payload.get("network", {}).get("up_mbps"),
            }
        )

        with self._sub_lock:
            for q in list(self._subscribers):
                q.append(payload)
        return payload

    # ------------------------------------------------------------ 主循环
    def run(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self.sample_once()
            except Exception:  # noqa: BLE001 - 永不因单次异常退出监控
                pass
            with self._interval_lock:
                interval = self.interval
            elapsed = time.monotonic() - started
            self._stop.wait(max(0.05, interval - elapsed))

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=self.run, name="powerlens-sampler", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop.set()

    def set_interval(self, value: float) -> float:
        value = min(max(float(value), config.MIN_INTERVAL), config.MAX_INTERVAL)
        with self._interval_lock:
            self.interval = value
        return value


def _gpu_util(gpu: dict) -> float | None:
    for item in gpu.get("gpus") or []:
        if item.get("util_percent") is not None:
            return float(item["util_percent"])
    return None
