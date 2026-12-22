"""模型估算器：没有电表时，用 TDP × 活动因子 + 部件基线给出功耗下限估计。

这是"最后一公里"的兜底方案，不追求 5% 精度，而是给出可解释、可校准的量级：
  * CPU  : TDP × (0.10 + 0.90 × u^1.15) × 频率修正
  * 内存 : 0.32 W/GB 已用（DDR4/DDR5 活跃读写经验值）
  * 存储 : 0.4 W 基线 + 吞吐增量
  * 网络 : 0.15 W 基线 + 吞吐增量
  * 显示 : 笔记本屏幕按面板功耗计入；桌面外接显示器不计（不属于主机）
  * 主板 : 平台基线

校准：一旦拿到实测整机功率，用 EMA 学一个全局 scale，下次估算自动贴近该机型。
"""
from __future__ import annotations

import json
import os
import time


def _default_tdp(model: str, threads: int, has_battery: bool) -> float:
    low = (model or "").lower()
    if any(k in low for k in ("xeon", "epyc", "threadripper")):
        # 容器/虚拟机里通常只暴露少数 vCPU，直接按 150W 会严重高估
        return 45.0 if threads <= 8 else 150.0
    if "apple m" in low or "apple" in low:
        return 22.0
    if any(k in low for k in ("celeron", "atom", "n100", "pentium")):
        return 10.0
    if has_battery:
        return 15.0 if threads <= 16 else 28.0
    return 65.0 if threads <= 12 else 105.0


class Estimator:
    def __init__(self, tdp_override: float | None = None) -> None:
        self.tdp_override = tdp_override
        self.scale = 1.0
        self.samples = 0

    def estimate(self, metrics: dict, has_battery: bool) -> dict:
        cpu = metrics.get("cpu") or {}
        mem = metrics.get("memory") or {}
        disk = metrics.get("disk") or {}
        net = metrics.get("network") or {}
        gpu = metrics.get("gpu") or {}

        threads = int(cpu.get("threads") or 1)
        model = cpu.get("model") or ""
        tdp = self.tdp_override or _default_tdp(model, threads, has_battery)

        util = min(max(float(cpu.get("percent") or 0.0) / 100.0, 0.0), 1.0)
        freq, freq_max = cpu.get("freq_mhz"), cpu.get("freq_max_mhz")
        freq_ratio = 1.0
        if freq and freq_max:
            freq_ratio = min(max(freq / freq_max, 0.45), 1.05)
        cpu_w = tdp * (0.10 + 0.90 * util ** 1.15) * (0.72 + 0.28 * freq_ratio)

        used_gb = float(mem.get("used_gb") or 0.0)
        dram_w = min(0.32 * used_gb, 14.0)

        disk_w = 0.4 + 0.25 * float(disk.get("read_mbps") or 0) + 0.15 * float(disk.get("write_mbps") or 0)
        disk_w = min(disk_w, 9.0)

        net_w = 0.15 + 0.35 * float(net.get("up_mbps") or 0) + 0.60 * float(net.get("down_mbps") or 0)
        net_w = min(net_w, 7.0)

        display_w = 4.5 if has_battery else 0.0

        gpu_w = 0.0
        measured_gpu = False
        for item in gpu.get("gpus") or []:
            if item.get("power_w"):
                gpu_w += float(item["power_w"])
                measured_gpu = True
        if not measured_gpu and gpu.get("available") and not has_battery:
            gpu_w = 6.0  # 独显 idle 下限

        base_w = 2.2 if has_battery else 3.6

        breakdown = {
            "cpu": round(cpu_w * self.scale, 2),
            "gpu": round(gpu_w * self.scale, 2),
            "dram": round(dram_w * self.scale, 2),
            "storage": round(disk_w * self.scale, 2),
            "network": round(net_w * self.scale, 2),
            "display": round(display_w * self.scale, 2),
            "base": round(base_w * self.scale, 2),
        }
        total = round(sum(breakdown.values()), 2)
        return {
            "breakdown": breakdown,
            "total_w": total,
            "tdp": tdp,
            "scale": round(self.scale, 3),
            "gpu_measured": measured_gpu,
        }

    def calibrate(self, measured_w: float, estimated_w: float) -> None:
        if measured_w <= 0 or estimated_w <= 0:
            return
        ratio = measured_w / estimated_w
        if not 0.3 <= ratio <= 3.5:
            return
        self.scale = round(0.85 * self.scale + 0.15 * ratio, 4)
        self.scale = min(max(self.scale, 0.4), 2.5)
        self.samples += 1

    # ---- 持久化 ----
    def to_dict(self) -> dict:
        return {"scale": self.scale, "samples": self.samples, "saved": time.time()}

    def load(self, payload: dict) -> None:
        try:
            self.scale = float(payload.get("scale") or 1.0)
            self.samples = int(payload.get("samples") or 0)
        except (TypeError, ValueError):
            pass
