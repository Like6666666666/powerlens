"""指标提供者：每个模块暴露 read(ctx) -> dict，互不依赖，可单独裁剪。"""
from . import cpu, disk, gpu, memory, network, processes, thermal

PROVIDERS = [cpu, memory, disk, network, gpu, thermal, processes]

__all__ = ["PROVIDERS", "cpu", "memory", "disk", "network", "gpu", "thermal", "processes"]
