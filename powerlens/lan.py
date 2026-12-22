"""局域网发现与多机聚合（LAN discovery & cluster aggregation）。

工作方式，全部基于标准库，不依赖任何外部服务：
  1. 广播发现：每台运行 PowerLens 的设备每 2 秒向 UDP 48770 广播一条 JSON 信标
     （节点 ID、名称、HTTP 端口、平台），同时监听该端口自动发现同网段的其他节点。
     信标只用于"发现"，不携带监控数据。
  2. 主动拉取：每个节点每 2 秒并发拉取已发现/手动添加节点的 /api/snapshot，
     超时 1.3 秒；成功即在线，连续失败标记离线。
  3. 聚合：把本机与所有在线节点的快照求和，得到"全域总功耗 / 平均 CPU /
     内存总量 / 网络吞吐 / 今日总能耗"，并通过 /api/cluster 交给面板。

安全边界：本功能是只读监控。局域网内的其他设备可以访问本机 HTTP 面板与只读指标，
默认不提供任何写操作（除了改采样率）。不需要局域网时用 `--no-lan` 或
`--host 127.0.0.1` 关闭。

同一台机器上可以启动多个实例（不同 HTTP 端口）互相发现，用于联调：
广播目标里包含 127.255.255.255，监听端设置 SO_REUSEPORT，同一主机的多个实例都能收到。
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed

import psutil

from . import config, platforms as pf

BEACON_APP = "PowerLens"
BEACON_INTERVAL = 2.0   # 信标广播周期（秒）
POLL_INTERVAL = 2.0     # 拉取对端快照周期（秒）
PEER_TTL = 10.0         # 超过该时长没有成功拉取即判离线
DISCOVERY_TTL = 30.0    # 发现型节点超过该时长没有信标即从列表移除
POLL_TIMEOUT = 1.3
HISTORY_POINTS = 180

_HOST_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,253}$")

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 局域网直连，绕过系统代理


# ------------------------------------------------------------------ 工具
def _local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))  # 不发包，仅让内核选出口网卡
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        sock.close()
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def _own_ipv4s() -> set[str]:
    """本机所有 IPv4 地址（含 127.0.0.1），用于识别“同机多实例”收到的信标。"""
    ips = {"127.0.0.1"}
    try:
        for addrs in psutil.net_if_addrs().values():
            for ad in addrs:
                if ad.family == socket.AF_INET and ad.address:
                    ips.add(ad.address)
    except (OSError, AttributeError):
        pass
    return ips


def _broadcast_targets() -> list[str]:
    targets = {"255.255.255.255", "127.255.255.255"}
    try:
        for addrs in psutil.net_if_addrs().values():
            for ad in addrs:
                if ad.family == socket.AF_INET and ad.broadcast:
                    targets.add(ad.broadcast)
    except (OSError, AttributeError):
        pass
    return sorted(targets)


def _fetch_json(url: str, timeout: float) -> tuple[dict | None, str | None]:
    """返回 (数据, 错误描述)。永不抛异常。"""
    try:
        with _OPENER.open(url, timeout=timeout) as resp:
            raw = resp.read()
        data = json.loads(raw.decode("utf-8", "ignore"))
        if isinstance(data, dict):
            return data, None
        return None, "返回格式异常"
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code}"
    except (urllib.error.URLError, socket.timeout, TimeoutError):
        return None, "连接超时或无响应"
    except (ValueError, OSError) as exc:
        return None, type(exc).__name__


def _load_identity(override_name: str | None) -> tuple[str, str]:
    path = os.path.join(config.state_dir(), "node.json")
    data: dict = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh) or {}
    except (OSError, ValueError):
        data = {}
    node_id = str(data.get("node_id") or uuid.uuid4().hex[:12])
    default_name = str(data.get("name") or socket.gethostname() or "PowerLens-Node")
    name = override_name or default_name
    if data.get("node_id") != node_id or data.get("name") != default_name:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"node_id": node_id, "name": default_name}, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError:
            pass
    return node_id, name


def parse_spec(spec: str, default_port: int = config.DEFAULT_PORT) -> tuple[str, int] | None:
    """解析 'host' / 'host:port' / 'http://host:port/'。"""
    raw = (spec or "").strip()
    if not raw:
        return None
    scheme = re.match(r"^[a-z][a-z0-9+.-]*://", raw, flags=re.I)
    if scheme:
        raw = raw[scheme.end():].split("/", 1)[0]  # 只对带协议的 URL 剥离路径
    host, port = raw, default_port
    if raw.count(":") == 1:
        host, port_s = raw.split(":", 1)
        if not port_s.isdigit():
            return None
        port = int(port_s)
    host = host.strip()
    if not _HOST_RE.match(host) or not (1 <= port <= 65535):
        return None
    return host, port


# ------------------------------------------------------------------ 主体
class LanManager:
    def __init__(
        self,
        collector,
        http_port: int,
        node_name: str | None = None,
        udp_port: int = config.LAN_PORT,
        enabled: bool = True,
    ) -> None:
        self.collector = collector
        self.http_port = int(http_port)
        self.node_id, self.node_name = _load_identity(node_name)
        self.udp_port = int(udp_port)
        self.enabled = bool(enabled)
        self.udp_error: str | None = None
        self._self_ip = _local_ip()
        self._own_ips = _own_ipv4s()

        self._peers: dict[str, dict] = {}
        self._lock = threading.RLock()
        self._history: deque = deque(maxlen=HISTORY_POINTS)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads: list[threading.Thread] = []
        self._listen_sock: socket.socket | None = None
        self._send_sock: socket.socket | None = None
        self._manual_path = os.path.join(config.state_dir(), "peers.json")
        self._load_manual()

    # ------------------------------------------------------------ 基础属性
    @property
    def local_ip(self) -> str:
        return self._self_ip

    # ------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if not self.enabled or self._threads:
            return
        if not self._start_listener():
            # 监听失败（端口被占用等）仍然可以主动广播与手动添加设备
            pass
        self._threads = [
            threading.Thread(target=self._beacon_loop, name="powerlens-beacon", daemon=True),
            threading.Thread(target=self._poll_loop, name="powerlens-peer-poll", daemon=True),
        ]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        for sock in (self._listen_sock, self._send_sock):
            try:
                if sock:
                    sock.close()
            except OSError:
                pass
        for t in self._threads:
            t.join(timeout=1.0)

    # ------------------------------------------------------------ 信标：监听
    def _start_listener(self) -> bool:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.bind(("", self.udp_port))
            sock.settimeout(0.5)
        except OSError as exc:
            self.udp_error = f"UDP {self.udp_port} 无法监听（{exc}）"
            try:
                sock.close()
            except OSError:
                pass
            return False
        self._listen_sock = sock
        threading.Thread(target=self._listen_loop, name="powerlens-beacon-rx", daemon=True).start()
        return True

    def _listen_loop(self) -> None:
        sock = self._listen_sock
        while not self._stop.is_set() and sock is not None:
            try:
                raw, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                payload = json.loads(raw.decode("utf-8", "ignore"))
            except ValueError:
                continue
            if not isinstance(payload, dict) or payload.get("app") != BEACON_APP:
                continue
            node_id = payload.get("node_id")
            port = payload.get("http_port")
            if not isinstance(node_id, str) or node_id == self.node_id:
                continue
            if not isinstance(port, int) or not (1 <= port <= 65535):
                continue
            try:
                self._on_beacon(payload, addr[0])
            except Exception:  # noqa: BLE001 - 恶意/畸形信标不能拖垮监听线程
                continue

    def _on_beacon(self, payload: dict, ip: str) -> None:
        now = time.time()
        # 同机多实例场景：信标经 eth0 广播回来时源地址是本机网卡 IP，此时改用回环地址拉取，
        # 既避免绕一圈网卡/防火墙，也兼容只监听 127.0.0.1 的实例（如 CI、单机多开测试）。
        if ip in self._own_ips:
            ip = "127.0.0.1"
        node_id = payload["node_id"]
        port = int(payload["http_port"])
        name = str(payload.get("name") or ip)[:64]
        platform_id = str(payload.get("platform") or "")[:24]
        platform_label = str(payload.get("platform_label") or platform_id)[:24]
        version = str(payload.get("version") or "")[:16]

        with self._lock:
            entry = self._peers.get(node_id)
            if entry is None:
                # 之前手动添加过同一地址：把手动条目升级为已发现节点，避免重复
                for key, cand in list(self._peers.items()):
                    if cand.get("ip") == ip and cand.get("port") == port and cand.get("node_id") in (None, node_id):
                        del self._peers[key]
                        cand["node_id"] = node_id
                        cand["key"] = node_id
                        self._peers[node_id] = cand
                        entry = cand
                        break
            if entry is None:
                entry = {
                    "key": node_id,
                    "node_id": node_id,
                    "ip": ip,
                    "port": port,
                    "manual": False,
                    "last_seen": 0.0,
                    "last_ok": None,
                    "snapshot": None,
                    "error": None,
                }
                self._peers[node_id] = entry
            if entry.get("ip") != ip and ip == "127.0.0.1":
                entry["ip"] = ip  # 先前记录的是本机网卡 IP，升级为回环地址
            entry["name"] = name
            entry["platform"] = platform_id
            entry["platform_label"] = platform_label
            entry["version"] = version
            entry["last_seen"] = now

    # ------------------------------------------------------------ 信标：广播
    def _beacon_payload(self) -> bytes:
        return json.dumps(
            {
                "app": BEACON_APP,
                "node_id": self.node_id,
                "name": self.node_name,
                "http_port": self.http_port,
                "platform": pf.current(),
                "platform_label": pf.label(),
                "version": config.VERSION,
            },
            ensure_ascii=False,
        ).encode("utf-8")

    def _beacon_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self._send_sock = sock
        targets = _broadcast_targets()
        while not self._stop.is_set():
            data = self._beacon_payload()
            ok = False
            last_err = None
            for target in targets:
                try:
                    sock.sendto(data, (target, self.udp_port))
                    ok = True
                except OSError as exc:
                    last_err = exc
            if ok:
                self.udp_error = None if self._listen_sock is not None else self.udp_error
            elif last_err is not None and self.udp_error is None and self._listen_sock is None:
                self.udp_error = f"无法发送广播（{last_err}）"
            self._stop.wait(BEACON_INTERVAL)

    # ------------------------------------------------------------ 主动拉取
    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self._poll_once()
            except Exception:  # noqa: BLE001 - 网络异常绝不退出
                pass
            self._wake.clear()
            self._stop.wait(max(0.2, POLL_INTERVAL - (time.monotonic() - started)))
            self._wake.set()

    def _poll_once(self) -> None:
        now = time.time()
        with self._lock:
            targets = [(e["key"], e["ip"], e["port"]) for e in self._peers.values()]
        if targets:
            with ThreadPoolExecutor(max_workers=min(16, len(targets))) as pool:
                futures = {
                    pool.submit(_fetch_json, f"http://{ip}:{port}/api/snapshot", POLL_TIMEOUT): key
                    for key, ip, port in targets
                }
                for fut in as_completed(futures):
                    key = futures[fut]
                    try:
                        snap, err = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        snap, err = None, type(exc).__name__
                    self._apply_poll(key, snap, err)

        now = time.time()
        with self._lock:
            for key, entry in list(self._peers.items()):
                if entry.get("manual"):
                    continue
                if now - float(entry.get("last_seen") or 0) > DISCOVERY_TTL:
                    del self._peers[key]

        summary = self._summarize(self._devices(now))
        with self._lock:
            self._history.append(
                {
                    "ts": int(now * 1000),
                    "power": summary["power_total_w"],
                    "cpu": summary["avg_cpu_percent"],
                    "online": summary["devices_online"],
                }
            )

    def _apply_poll(self, key: str, snap: dict | None, err: str | None) -> None:
        now = time.time()
        valid = isinstance(snap, dict) and "power" in snap and "cpu" in snap
        with self._lock:
            entry = self._peers.get(key)
            if entry is None:
                return
            if valid:
                entry["snapshot"] = snap
                entry["last_ok"] = now
                entry["error"] = None
                host = snap.get("host") or {}
                if not entry.get("name"):
                    entry["name"] = host.get("name") or entry["ip"]
                entry["platform"] = entry.get("platform") or host.get("platform_id")
                entry["platform_label"] = entry.get("platform_label") or host.get("platform")
                entry["version"] = entry.get("version") or host.get("version")
            else:
                entry["error"] = err or "无响应"

    # ------------------------------------------------------------ 手动添加 / 移除
    def add_manual_spec(self, spec: str) -> dict:
        parsed = parse_spec(spec)
        if not parsed:
            return {"ok": False, "error": "地址格式应为 192.168.1.5 或 192.168.1.5:8770"}
        return self.add_manual(parsed[0], parsed[1])

    def add_manual(self, host: str, port: int | None = None, name: str | None = None) -> dict:
        host = (host or "").strip()
        try:
            port = int(port or config.DEFAULT_PORT)
        except (TypeError, ValueError):
            return {"ok": False, "error": "端口无效"}
        if not _HOST_RE.match(host) or not (1 <= port <= 65535):
            return {"ok": False, "error": "主机名或端口无效"}
        if self._is_self(host, port):
            return {"ok": False, "error": "不能添加本机自身"}

        now = time.time()
        with self._lock:
            for entry in self._peers.values():
                if entry.get("ip") == host and entry.get("port") == port:
                    entry["manual"] = True
                    if name:
                        entry["name"] = name
                    self._save_manual()
                    self._wake.set()
                    return {"ok": True, "peer": self._public_peer(entry)}
            key = f"{host}:{port}"
            entry = {
                "key": key,
                "node_id": None,
                "name": name or host,
                "ip": host,
                "port": port,
                "manual": True,
                "platform": None,
                "platform_label": None,
                "version": None,
                "last_seen": 0.0,
                "last_ok": None,
                "snapshot": None,
                "error": None,
            }
            self._peers[key] = entry
            self._save_manual()
            self._wake.set()
            return {"ok": True, "peer": self._public_peer(entry)}

    def remove_manual(self, key: str | None = None, host: str | None = None, port: int | None = None) -> bool:
        removed = False
        with self._lock:
            target_key = key
            if target_key is None and host:
                try:
                    port_i = int(port or config.DEFAULT_PORT)
                except (TypeError, ValueError):
                    return False
                for k, e in self._peers.items():
                    if e.get("ip") == host and e.get("port") == port_i:
                        target_key = k
                        break
            entry = self._peers.get(target_key) if target_key else None
            if entry is None or not entry.get("manual"):
                return False
            entry["manual"] = False
            removed = True
            # 不是通过信标发现的节点（或信标早已过期）直接删除；发现型节点仅取消"手动"标记
            if not entry.get("node_id") or time.time() - float(entry.get("last_seen") or 0) > DISCOVERY_TTL:
                del self._peers[target_key]
            self._save_manual()
        return removed

    def _is_self(self, host: str, port: int) -> bool:
        if int(port) != self.http_port:
            return False
        return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0", self._self_ip)

    def _public_peer(self, entry: dict) -> dict:
        return {
            "key": entry["key"],
            "node_id": entry.get("node_id"),
            "name": entry.get("name"),
            "ip": entry["ip"],
            "port": entry["port"],
            "manual": bool(entry.get("manual")),
        }

    # ------------------------------------------------------------ 持久化（手动设备）
    def _load_manual(self) -> None:
        try:
            with open(self._manual_path, "r", encoding="utf-8") as fh:
                payload = json.load(fh) or {}
        except (OSError, ValueError):
            return
        for item in payload.get("peers") or []:
            if isinstance(item, dict) and item.get("host"):
                self.add_manual(str(item["host"]), item.get("port"), item.get("name"))

    def _save_manual(self) -> None:
        items = [
            {"host": e["ip"], "port": e["port"], "name": e.get("name")}
            for e in self._peers.values()
            if e.get("manual")
        ]
        try:
            os.makedirs(os.path.dirname(self._manual_path), exist_ok=True)
            tmp = self._manual_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"peers": items}, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self._manual_path)
        except OSError:
            pass

    # ------------------------------------------------------------ 网段扫描
    def scan(self, cidr: str, port: int | None = None, max_hosts: int = 1024) -> dict:
        try:
            port = int(port or config.DEFAULT_PORT)
        except (TypeError, ValueError):
            return {"ok": False, "error": "端口无效"}
        if not (1 <= port <= 65535):
            return {"ok": False, "error": "端口无效"}
        try:
            net = ipaddress.ip_network((cidr or "").strip(), strict=False)
        except ValueError:
            return {"ok": False, "error": "网段格式无效，例如 192.168.1.0/24"}
        if net.version != 4:
            return {"ok": False, "error": "目前只支持 IPv4 网段"}
        # 先按地址数判断规模，再展开主机列表：/8 展开成 1600 万条会把进程拖死
        usable = max(net.num_addresses - 2, 1) if net.prefixlen < 31 else net.num_addresses
        if usable > max_hosts:
            return {"ok": False, "error": f"网段过大（{usable} 个地址），最多 {max_hosts} 个"}
        hosts = [str(h) for h in net.hosts()] or [str(net.network_address)]

        def probe(ip: str) -> str | None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(0.25)
            try:
                if sock.connect_ex((ip, port)) != 0:
                    return None
            except OSError:
                return None
            finally:
                sock.close()
            info, _ = _fetch_json(f"http://{ip}:{port}/api/info", 1.0)
            if info and info.get("app") == config.APP_NAME:
                return ip
            return None

        found_ips: list[str] = []
        with ThreadPoolExecutor(max_workers=64) as pool:
            for fut in as_completed([pool.submit(probe, ip) for ip in hosts]):
                try:
                    ip = fut.result()
                except Exception:  # noqa: BLE001
                    ip = None
                if ip:
                    found_ips.append(ip)

        added, self_skipped = [], False
        for ip in sorted(found_ips):
            if self._is_self(ip, port):
                self_skipped = True
                continue
            res = self.add_manual(ip, port)
            if res.get("ok"):
                added.append(ip)
        return {
            "ok": True,
            "cidr": str(net),
            "port": port,
            "scanned": len(hosts),
            "found": added,
            "self_skipped": self_skipped,
        }

    # ------------------------------------------------------------ 聚合输出
    def _self_device(self, now: float) -> dict:
        snap = self.collector.latest
        base = {
            "key": "self",
            "node_id": self.node_id,
            "name": self.node_name,
            "ip": self._self_ip,
            "port": self.http_port,
            "platform": pf.current(),
            "platform_label": pf.label(),
            "version": config.VERSION,
            "is_self": True,
            "manual": False,
            "online": True,
            "error": None,
        }
        if snap is None:
            base.update(
                power_w=None, power_mode=None, power_source=None, cpu_percent=None,
                mem_percent=None, mem_used_gb=None, mem_total_gb=None, temp_c=None,
                today_wh=None, net_down_mbps=None, net_up_mbps=None, ts=None,
            )
            return base
        base.update(self._extract(snap))
        return base

    def _peer_device(self, entry: dict, now: float) -> dict:
        online = bool(entry.get("last_ok") and now - float(entry["last_ok"]) < PEER_TTL)
        base = {
            "key": entry["key"],
            "node_id": entry.get("node_id"),
            "name": entry.get("name") or entry["ip"],
            "ip": entry["ip"],
            "port": entry["port"],
            "platform": entry.get("platform") or "unknown",
            "platform_label": entry.get("platform_label") or entry.get("platform") or "未知",
            "version": entry.get("version"),
            "is_self": False,
            "manual": bool(entry.get("manual")),
            "online": online,
            "error": None if online else (entry.get("error") or "等待首次连接"),
            "last_ok": entry.get("last_ok"),
        }
        snap = entry.get("snapshot")
        if isinstance(snap, dict):
            base.update(self._extract(snap))
        else:
            base.update(
                power_w=None, power_mode=None, power_source=None, cpu_percent=None,
                mem_percent=None, mem_used_gb=None, mem_total_gb=None, temp_c=None,
                today_wh=None, net_down_mbps=None, net_up_mbps=None, ts=None,
            )
        return base

    @staticmethod
    def _extract(snap: dict) -> dict:
        power = snap.get("power") or {}
        cpu = snap.get("cpu") or {}
        mem = snap.get("memory") or {}
        net = snap.get("network") or {}
        thermal = snap.get("thermal") or {}
        temps = [v for v in (cpu.get("temp_c"), thermal.get("max_temp_c")) if isinstance(v, (int, float))]
        return {
            "power_w": power.get("total_w"),
            "power_mode": power.get("mode"),
            "power_source": power.get("source"),
            "cpu_percent": cpu.get("percent"),
            "mem_percent": mem.get("percent"),
            "mem_used_gb": mem.get("used_gb"),
            "mem_total_gb": mem.get("total_gb"),
            "temp_c": round(max(temps), 1) if temps else None,
            "today_wh": power.get("today_wh"),
            "net_down_mbps": net.get("down_mbps"),
            "net_up_mbps": net.get("up_mbps"),
            "ts": snap.get("ts"),
        }

    def _devices(self, now: float) -> list[dict]:
        devices = [self._self_device(now)]
        with self._lock:
            peers = list(self._peers.values())
        for entry in peers:
            devices.append(self._peer_device(entry, now))
        devices.sort(key=lambda d: (0 if d["is_self"] else 1, 0 if d["online"] else 1, -(d.get("power_w") or 0)))
        return devices

    @staticmethod
    def _summarize(devices: list[dict]) -> dict:
        online = [d for d in devices if d.get("online")]
        by_mode = {"measured": 0.0, "hybrid": 0.0, "estimated": 0.0}
        power_total = 0.0
        estimated_devices = 0
        for d in online:
            w = d.get("power_w")
            if not isinstance(w, (int, float)):
                continue
            power_total += w
            mode = d.get("power_mode")
            if mode in by_mode:
                by_mode[mode] += w
            if mode == "estimated":
                estimated_devices += 1

        def collect(field):
            return [d[field] for d in online if isinstance(d.get(field), (int, float))]

        cpu_vals = collect("cpu_percent")
        temps = collect("temp_c")
        platforms: dict[str, int] = {}
        for d in online:
            label = d.get("platform_label") or "未知"
            platforms[label] = platforms.get(label, 0) + 1

        mem_used = sum(collect("mem_used_gb"))
        mem_total = sum(collect("mem_total_gb"))
        today_wh = sum(collect("today_wh"))
        return {
            "devices_total": len(devices),
            "devices_online": len(online),
            "power_total_w": round(power_total, 2),
            "power_by_mode": {k: round(v, 2) for k, v in by_mode.items()},
            "power_estimated_devices": estimated_devices,
            "avg_cpu_percent": round(sum(cpu_vals) / len(cpu_vals), 1) if cpu_vals else None,
            "max_cpu_percent": round(max(cpu_vals), 1) if cpu_vals else None,
            "mem_used_gb": round(mem_used, 2),
            "mem_total_gb": round(mem_total, 2),
            "mem_percent": round(mem_used / mem_total * 100, 1) if mem_total > 0 else None,
            "net_down_mbps": round(sum(collect("net_down_mbps")), 2),
            "net_up_mbps": round(sum(collect("net_up_mbps")), 2),
            "today_wh": round(today_wh, 3),
            "today_cost": round(today_wh / 1000 * config.ELECTRICITY_PRICE, 4),
            "max_temp_c": round(max(temps), 1) if temps else None,
            "platforms": platforms,
        }

    def cluster(self) -> dict:
        now = time.time()
        devices = self._devices(now)
        with self._lock:
            history = list(self._history)
            peers = [self._public_peer(e) for e in self._peers.values()]
        return {
            "enabled": self.enabled,
            "node_id": self.node_id,
            "name": self.node_name,
            "ip": self._self_ip,
            "port": self.http_port,
            "udp_port": self.udp_port,
            "udp_error": self.udp_error,
            "updated_at": int(now * 1000),
            "summary": self._summarize(devices),
            "devices": devices,
            "peers": peers,
            "history": history,
        }