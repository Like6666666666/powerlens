"""电池 / 整机功率读取器。

覆盖四条互不相同的底层路径，统一输出同一份 dict：
  sysfs   —— Linux / Android / HarmonyOS（Linux 内核）：电压 × 电流 直接算功率
  ioreg   —— macOS：AppleSmartBattery 的 InstantAmperage × Voltage
  wmi     —— Windows：root/wmi:BatteryStatus 的 DischargeRate(mW)
  psutil  —— 兜底，只拿电量百分比与剩余时间
"""
from __future__ import annotations

import glob
import json
import os
import re
import time

from .. import platforms as pf

_PROC = ("Charging", "Discharging", "Full", "Not charging", "Unknown")
_state = {"ps_ok": None, "ps_checked": 0.0, "last": None, "last_t": 0.0}
_TTL = 2.0


def _sysfs_dirs() -> list[str]:
    root = pf.power_supply_root()
    dirs = [d for d in glob.glob(os.path.join(root, "*")) if os.path.isdir(d)]
    return [
        d
        for d in dirs
        if os.path.basename(d).upper().startswith("BAT") or os.path.basename(d) == "battery"
    ]


def available() -> bool:
    plat = pf.current()
    if plat in (pf.LINUX, pf.ANDROID, pf.HARMONYOS):
        return bool(_sysfs_dirs())
    try:
        import psutil

        return psutil.sensors_battery() is not None
    except (ImportError, AttributeError, OSError):
        return False


# ---------------------------------------------------------------- sysfs
def _read_linux(battery_dir: str) -> dict | None:
    read = lambda name: pf.read_text(os.path.join(battery_dir, name))
    read_i = lambda name: pf.read_int(os.path.join(battery_dir, name))

    status = (read("status") or "Unknown").strip()
    percent = None
    cap = read_i("capacity")
    if cap is not None:
        percent = float(cap)
    else:
        now, full = read_i("energy_now"), read_i("energy_full")
        if now is not None and full:
            percent = round(now / full * 100, 1)

    watts = None
    power_now = read_i("power_now")
    voltage = read_i("voltage_now")
    current = read_i("current_now")
    if power_now is not None and power_now != 0:
        watts = power_now / 1e6
    elif voltage and current:
        watts = voltage * current / 1e12
        if watts < 0:
            watts = -watts

    energy_now = read_i("energy_now")
    energy_full = read_i("energy_full")
    energy_now_wh = energy_full_wh = None
    if energy_now is not None:
        energy_now_wh = round(energy_now / 1e6, 2)
    if energy_full is not None:
        energy_full_wh = round(energy_full / 1e6, 2)
    if energy_now_wh is None and read_i("charge_now") is not None and voltage:
        energy_now_wh = round(read_i("charge_now") * voltage / 1e12, 2)
        full = read_i("charge_full")
        energy_full_wh = round(full * voltage / 1e12, 2) if full else None

    return {
        "source": "sysfs",
        "percent": percent,
        "state": status,
        "plugged": status in ("Charging", "Full", "Not charging"),
        "watts": round(watts, 2) if watts is not None else None,
        "energy_now_wh": energy_now_wh,
        "energy_full_wh": energy_full_wh,
    }


# ---------------------------------------------------------------- macOS
_IOREG_RE = re.compile(r'"(\w+)"\s*=\s*(-?\d+)')


def _read_macos() -> dict | None:
    out = pf.run(["ioreg", "-rn", "AppleSmartBattery"], timeout=3.0)
    info: dict[str, int] = {}
    if out:
        for key, value in _IOREG_RE.findall(out):
            info[key] = int(value)

    percent = plugged = None
    try:
        import psutil

        snap = psutil.sensors_battery()
        if snap is not None:
            percent = round(snap.percent, 1)
            plugged = snap.power_plugged
    except (ImportError, AttributeError, OSError):
        pass

    voltage_mv = info.get("Voltage") or 0
    amps_ma = info.get("InstantAmperage") or info.get("Amperage") or 0
    watts = None
    if voltage_mv and amps_ma:
        watts = abs(voltage_mv * amps_ma) / 1e6  # mV * mA = µW

    energy_now_wh = energy_full_wh = None
    if voltage_mv and info.get("CurrentCapacity"):
        energy_now_wh = round(info["CurrentCapacity"] * voltage_mv / 1e6, 2)
    if voltage_mv and info.get("MaxCapacity"):
        energy_full_wh = round(info["MaxCapacity"] * voltage_mv / 1e6, 2)

    if percent is None and info.get("MaxCapacity"):
        percent = round(info.get("CurrentCapacity", 0) / info["MaxCapacity"] * 100, 1)
    if plugged is None:
        plugged = bool(info.get("ExternalConnected"))
    charging = bool(info.get("IsCharging"))
    state = "Charging" if charging else ("Full" if plugged else "Discharging")

    return {
        "source": "ioreg",
        "percent": percent,
        "state": state,
        "plugged": bool(plugged),
        "watts": round(watts, 2) if watts else None,
        "energy_now_wh": energy_now_wh,
        "energy_full_wh": energy_full_wh,
    }


# ---------------------------------------------------------------- Windows
def _powershell(script: str) -> str | None:
    return pf.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=6.0,
    )


def _read_windows() -> dict | None:
    now = time.time()
    if _state["ps_ok"] is False and now - _state["ps_checked"] < 60:
        return None

    script = (
        "$b = Get-CimInstance -Namespace root/wmi -ClassName BatteryStatus -ErrorAction SilentlyContinue "
        "| Select-Object -First 1; "
        "if ($b) { @{discharge=$b.DischargeRate; voltage=$b.Voltage; "
        "remaining=$b.RemainingCapacity; full=$b.FullChargedCapacity; "
        "online=$b.PowerOnline} | ConvertTo-Json -Compress }"
    )
    raw = _powershell(script)
    if not raw:
        _state.update(ps_ok=False, ps_checked=now)
        return None

    try:
        data = json.loads(raw.strip())
    except ValueError:
        _state.update(ps_ok=False, ps_checked=now)
        return None
    _state.update(ps_ok=True, ps_checked=now)

    voltage_mv = data.get("voltage") or 0
    discharge_mw = data.get("discharge") or 0
    watts = discharge_mw / 1000 if discharge_mw else None

    remaining = data.get("remaining") or 0  # mWh
    full = data.get("full") or 0
    percent = round(remaining / full * 100, 1) if full else None
    online = bool(data.get("online"))

    return {
        "source": "wmi",
        "percent": percent,
        "state": "Charging" if online and (percent or 0) < 100 else ("Full" if online else "Discharging"),
        "plugged": online,
        "watts": round(watts, 2) if watts else None,
        "energy_now_wh": round(remaining / 1000, 2) if remaining else None,
        "energy_full_wh": round(full / 1000, 2) if full else None,
    }


class BatteryReader:
    def __init__(self) -> None:
        self.platform = pf.current()
        self._dirs = _sysfs_dirs() if self.platform in (pf.LINUX, pf.ANDROID, pf.HARMONYOS) else []
        if self.platform == pf.WINDOWS:
            # WMI 较慢：只在需要时按 TTL 调用
            self._cache_t = 0.0

    @property
    def ok(self) -> bool:
        return bool(self._dirs) or self.platform in (pf.MACOS, pf.WINDOWS)

    def read(self) -> dict | None:
        now = time.monotonic()
        if _state["last"] is not None and now - _state["last_t"] < _TTL:
            return _state["last"]

        data = None
        try:
            if self.platform in (pf.LINUX, pf.ANDROID, pf.HARMONYOS):
                for path in self._dirs:
                    data = _read_linux(path)
                    if data and data.get("percent") is not None:
                        break
            elif self.platform == pf.MACOS:
                data = _read_macos()
            elif self.platform == pf.WINDOWS:
                data = _read_windows()
        except Exception:  # noqa: BLE001
            data = None

        if data is not None:
            data["available"] = True
            _state.update(last=data, last_t=now)
        return data
