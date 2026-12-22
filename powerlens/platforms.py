"""平台探测与底层读取工具。

PowerLens 的跨平台策略：核心引擎只用「最小公分母」接口（psutil + 标准库），
所有平台差异都下沉到本模块与 power/ 目录下的读取器，任何读取器失败都必须
降级而不是抛异常——监控软件自身绝不能把被测机器拖垮。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from functools import lru_cache

WINDOWS = "windows"
MACOS = "macos"
LINUX = "linux"
ANDROID = "android"
HARMONYOS = "harmonyos"
IOS = "ios"
UNKNOWN = "unknown"

LABELS = {
    WINDOWS: "Windows",
    MACOS: "macOS",
    LINUX: "Linux",
    ANDROID: "Android",
    HARMONYOS: "HarmonyOS",
    IOS: "iOS",
    UNKNOWN: "Unknown",
}


@lru_cache(maxsize=1)
def current() -> str:
    """返回当前运行平台标识。"""
    if sys.platform.startswith("win"):
        return WINDOWS
    if sys.platform == "darwin":
        return MACOS
    if sys.platform.startswith("linux"):
        prefix = os.environ.get("PREFIX", "")
        if (
            os.environ.get("ANDROID_ROOT")
            or os.path.exists("/system/build.prop")
            or "com.termux" in prefix
        ):
            return ANDROID
        if os.path.exists("/system/etc/param/ohos.para") or os.path.exists("/system/etc/ohos-release"):
            return HARMONYOS
        return LINUX
    if sys.platform == "ios":
        return IOS
    return UNKNOWN


def label() -> str:
    return LABELS.get(current(), current())


def read_text(path: str, default: str | None = None) -> str | None:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read().strip()
    except OSError:
        return default


def read_int(path: str) -> int | None:
    raw = read_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def run(cmd: list[str] | str, timeout: float = 4.0, shell: bool = False) -> str | None:
    """执行外部命令，失败一律返回 None。"""
    try:
        out = subprocess.run(
            cmd,
            shell=shell,
            timeout=timeout,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if out.returncode != 0:
            return None
        return out.stdout.decode("utf-8", "ignore")
    except (OSError, subprocess.SubprocessError):
        return None


def has_binary(name: str) -> bool:
    return shutil.which(name) is not None


def is_root() -> bool:
    if current() == WINDOWS:
        return False
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


def power_supply_root() -> str:
    """/sys/class/power_supply 在 Linux / Android / HarmonyOS(Linux 内核) 上通用。"""
    return os.environ.get("POWERLENS_SYS_POWER_SUPPLY", "/sys/class/power_supply")


def rapl_root() -> str:
    return os.environ.get("POWERLENS_SYS_POWERCAP", "/sys/class/powercap")


def capabilities() -> dict:
    """给前端展示的能力矩阵，避免用户误以为"没数据=坏了"。"""
    from . import power

    plat = current()
    return {
        "platform": plat,
        "platform_label": label(),
        "python": sys.version.split()[0],
        "fidelity": power.describe_fidelity(),
        "sensors": {
            "rapl": power.rapl_available(),
            "battery": power.battery_available(),
            "gpu": has_binary("nvidia-smi") or plat in (MACOS, WINDOWS),
            "thermal": plat in (LINUX, ANDROID, MACOS),
        },
    }
