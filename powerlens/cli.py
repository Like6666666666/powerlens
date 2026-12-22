"""命令行入口：python -m powerlens / powerlens。"""
from __future__ import annotations

import argparse
import json
import sys
import time
import webbrowser

from . import __version__, config, platforms as pf
from .collector import Collector
from .lan import LanManager
from .server import serve

BANNER = r"""
  ____                       _                    _
 |  _ \ _____      _____ _ __| |    ___ _ __  ___| |
 | |_) / _ \ \ /\ / / _ \ '__| |   / _ \ '_ \/ __| |
 |  __/ (_) \ V  V /  __/ |  | |__|  __/ | | \__ \_|
 |_|   \___/ \_/\_/ \___|_|  |_____\___|_| |_|___(_)
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="powerlens",
        description="PowerLens · 跨平台实时功耗与性能监测（Windows / macOS / Linux / Android / HarmonyOS）",
    )
    p.add_argument(
        "--host", default=config.DEFAULT_HOST,
        help="监听地址（默认 0.0.0.0，局域网可访问；仅本机使用请传 127.0.0.1）",
    )
    p.add_argument("--port", type=int, default=config.DEFAULT_PORT, help="监听端口（默认 8770）")
    p.add_argument("--interval", type=float, default=config.DEFAULT_INTERVAL, help="采样周期秒（0.5~10）")
    p.add_argument("--history", type=int, default=config.HISTORY_POINTS, help="历史环形缓冲点数")
    p.add_argument("--tdp", type=float, default=None, help="手动指定 CPU TDP（瓦），影响估算精度")
    p.add_argument("--name", default=None, help="本机在局域网中显示的名称（默认取主机名）")
    p.add_argument("--lan-port", type=int, default=config.LAN_PORT, help="局域网发现使用的 UDP 端口（默认 48770）")
    p.add_argument("--no-lan", action="store_true", help="关闭局域网发现与多机聚合")
    p.add_argument("--peer", action="append", default=[], metavar="HOST[:PORT]",
                   help="手动添加局域网设备（可重复），例如 --peer 192.168.1.5:8770")
    p.add_argument("--scan", default=None, metavar="CIDR",
                   help="启动时扫描一次网段并添加设备，例如 192.168.1.0/24")
    p.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    p.add_argument("--json", action="store_true", help="只采样一次并以 JSON 输出（供原生端/脚本调用）")
    p.add_argument("--version", action="version", version=f"PowerLens {__version__}")
    return p


def _safe_stdio() -> None:
    """Windows 控制台默认非 UTF-8（英文系统 cp1252），中文横幅/JSON 会编码失败；
    统一改成 UTF-8 并允许替换字符；--windowed 打包时 stdout 为 None，直接跳过。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError, AttributeError):
            pass


def main(argv: list[str] | None = None) -> int:
    _safe_stdio()
    args = build_parser().parse_args(argv)
    if args.tdp:
        config.TDP_OVERRIDE = args.tdp

    collector = Collector(interval=args.interval, history=max(60, args.history))

    if args.json:
        collector.sample_once()  # 预热差值
        time.sleep(min(1.0, max(0.3, args.interval)))
        payload = collector.sample_once()
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, default=str)
        sys.stdout.write("\n")
        return 0

    collector.start()
    httpd = serve(args.host, args.port, collector)
    actual_port = httpd.server_address[1]

    lan = LanManager(
        collector,
        actual_port,
        node_name=args.name,
        udp_port=args.lan_port,
        enabled=config.LAN_ENABLED and not args.no_lan,
    )
    httpd.lan = lan
    for spec in args.peer:
        res = lan.add_manual_spec(spec)
        if not res.get("ok"):
            print(f"  手动设备 {spec} 添加失败：{res.get('error')}")
    lan.start()

    if args.scan and lan.enabled:
        result = lan.scan(args.scan)
        if result.get("ok"):
            print(f"  扫描 {result['cidr']}：探测 {result['scanned']} 个地址，发现 {len(result['found'])} 台设备")
        else:
            print(f"  扫描失败：{result.get('error')}")

    local_url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::', '') else args.host}:{actual_port}/"
    lan_url = f"http://{lan.local_ip}:{actual_port}/"

    print(BANNER)
    print(f"  平台      {pf.label()}  ·  Python {sys.version.split()[0]}")
    print(f"  服务地址  {local_url}")
    if args.host in ("0.0.0.0", "::", ""):
        print(f"  局域网    {lan_url}")
    print(f"  采样周期  {collector.interval:g}s   历史窗口 {collector.history.maxlen} 点")
    print(f"  功耗保真  {pf.capabilities()['fidelity']}")
    if lan.enabled:
        print(f"  局域网    已启用 · UDP {lan.udp_port} · 节点名「{lan.node_name}」")
        if lan.udp_error:
            print(f"  ⚠ {lan.udp_error}（仍可手动添加设备或扫描网段）")
    else:
        print("  局域网    已关闭（--no-lan）")
    print("  按 Ctrl+C 退出\n")

    if not args.no_browser:
        try:
            webbrowser.open(local_url)
        except Exception:  # noqa: BLE001 - 无图形界面时静默
            pass

    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n  正在停止…")
        lan.stop()
        collector.stop()
        httpd.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())