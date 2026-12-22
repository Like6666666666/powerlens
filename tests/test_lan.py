"""局域网发现、设备管理与多机聚合测试。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from powerlens.collector import Collector  # noqa: E402
from powerlens.lan import LanManager, parse_spec  # noqa: E402
from powerlens.server import PowerLensServer  # noqa: E402

_OPENER = __import__("urllib.request", fromlist=["build_opener"]).build_opener(
    __import__("urllib.request", fromlist=["ProxyHandler"]).ProxyHandler({})
)


@contextmanager
def home(path: str):
    old = os.environ.get("POWERLENS_HOME")
    os.environ["POWERLENS_HOME"] = path
    try:
        yield path
    finally:
        if old is None:
            os.environ.pop("POWERLENS_HOME", None)
        else:
            os.environ["POWERLENS_HOME"] = old


def fake_snapshot(power_w: float, mode: str, cpu: float, mem_used: float, mem_total: float,
                  today_wh: float = 1.0, temp: float | None = None, down: float = 2.0) -> dict:
    return {
        "ts": int(time.time() * 1000),
        "cpu": {"percent": cpu, "temp_c": temp},
        "memory": {"percent": round(mem_used / mem_total * 100, 1), "used_gb": mem_used,
                   "total_gb": mem_total, "available_gb": mem_total - mem_used},
        "network": {"down_mbps": down, "up_mbps": 0.5},
        "thermal": {"max_temp_c": None},
        "power": {"total_w": power_w, "mode": mode, "source": "test", "today_wh": today_wh},
        "host": {"name": "peer", "platform": "Linux", "platform_id": "linux", "version": "0.1.0"},
    }


def free_udp_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class ParseSpecTests(unittest.TestCase):
    def test_parse_variants(self):
        self.assertEqual(parse_spec("192.168.1.5"), ("192.168.1.5", 8770))
        self.assertEqual(parse_spec("192.168.1.5:9000"), ("192.168.1.5", 9000))
        self.assertEqual(parse_spec("http://nas.local:81/"), ("nas.local", 81))
        self.assertEqual(parse_spec(" my-pc.lan "), ("my-pc.lan", 8770))

    def test_reject_invalid(self):
        for bad in ("", "   ", "bad host!!", "host:abc", "host:99999", "host:0", "a/b"):
            self.assertIsNone(parse_spec(bad), bad)


class AggregateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="powerlens-lan-")
        with home(self.tmp):
            self.collector = Collector(interval=1.0)
            self.collector.latest = fake_snapshot(20.0, "measured", 40.0, 4.0, 16.0, today_wh=10.0, temp=55.0)
            self.lan = LanManager(self.collector, 8770, node_name="本机", udp_port=free_udp_port(), enabled=False)

    def test_summary_sums_online_devices_only(self):
        # 一台在线对端（估算 30W）
        res = self.lan.add_manual("10.0.0.5", 8770)
        self.assertTrue(res["ok"])
        self.lan._apply_poll("10.0.0.5:8770", fake_snapshot(30.0, "estimated", 20.0, 2.0, 8.0, today_wh=5.0, temp=61.0, down=1.0), None)
        # 一台离线对端（不参与求和）
        self.lan.add_manual("10.0.0.9", 8770)

        data = self.lan.cluster()
        s = data["summary"]
        self.assertEqual(s["devices_total"], 3)
        self.assertEqual(s["devices_online"], 2)
        self.assertAlmostEqual(s["power_total_w"], 50.0, places=2)
        self.assertEqual(s["power_by_mode"]["measured"], 20.0)
        self.assertEqual(s["power_by_mode"]["estimated"], 30.0)
        self.assertEqual(s["power_estimated_devices"], 1)
        self.assertAlmostEqual(s["avg_cpu_percent"], 30.0, places=1)
        self.assertEqual(s["max_cpu_percent"], 40.0)
        self.assertAlmostEqual(s["mem_used_gb"], 6.0, places=2)
        self.assertAlmostEqual(s["mem_total_gb"], 24.0, places=2)
        self.assertAlmostEqual(s["today_wh"], 15.0, places=3)
        self.assertEqual(s["max_temp_c"], 61.0)
        self.assertEqual(s["platforms"], {"Linux": 2})
        self.assertAlmostEqual(s["net_down_mbps"], 3.0, places=2)

        offline = [d for d in data["devices"] if not d["online"]]
        self.assertEqual(len(offline), 1)
        self.assertEqual(offline[0]["ip"], "10.0.0.9")
        self.assertIsNone(offline[0]["power_w"])
        self.assertTrue(offline[0]["manual"])
        self.assertEqual(data["devices"][0]["is_self"], True)

    def test_self_cannot_be_added(self):
        self.assertFalse(self.lan.add_manual("127.0.0.1", 8770)["ok"])
        self.assertFalse(self.lan.add_manual(self.lan.local_ip, 8770)["ok"])
        # 同一 IP 不同端口是允许的（同机多实例联调）
        self.assertTrue(self.lan.add_manual("127.0.0.1", 8771)["ok"])

    def test_manual_persist_and_remove(self):
        self.lan.add_manual("10.0.0.5", 9000, name="客厅主机")
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "peers.json")))

        with home(self.tmp):
            reloaded = LanManager(self.collector, 8770, udp_port=free_udp_port(), enabled=False)
        self.assertEqual(len(reloaded.peers if hasattr(reloaded, "peers") else reloaded.cluster()["peers"]), 1)
        entry = reloaded.cluster()["peers"][0]
        self.assertEqual((entry["ip"], entry["port"], entry["name"]), ("10.0.0.5", 9000, "客厅主机"))

        self.assertTrue(reloaded.remove_manual(key="10.0.0.5:9000"))
        self.assertFalse(reloaded.remove_manual(key="10.0.0.5:9000"))
        self.assertEqual(len(reloaded.cluster()["devices"]), 1)  # 只剩本机

    def test_discovered_expiry(self):
        now = time.time()
        self.lan._on_beacon(
            {"app": "PowerLens", "node_id": "abc123", "name": "远端", "http_port": 8770,
             "platform": "windows", "platform_label": "Windows", "version": "0.1.0"},
            "10.0.0.7",
        )
        entry = self.lan.cluster()["devices"]
        self.assertEqual(len(entry), 2)
        self.assertEqual(entry[1]["name"], "远端")
        # 模拟信标过期后一轮清理
        self.lan._peers["abc123"]["last_seen"] = now - 3600
        self.lan._poll_once()
        self.assertEqual(len(self.lan.cluster()["devices"]), 1)


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="powerlens-lan-api-")
        with home(cls.tmp):
            cls.collector = Collector(interval=1.0)
            cls.collector.latest = fake_snapshot(12.5, "estimated", 10.0, 1.0, 8.0)
            cls.httpd = PowerLensServer(("127.0.0.1", 0), cls.collector)
            cls.port = cls.httpd.server_address[1]
            with home(cls.tmp):
                cls.lan = LanManager(cls.collector, cls.port, udp_port=free_udp_port(), enabled=False)
            cls.httpd.lan = cls.lan
            threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.collector.stop()

    def _call(self, path: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        req = Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with _OPENER.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_cluster_endpoint(self):
        status, data = self._call("/api/cluster")
        self.assertEqual(status, 200)
        self.assertFalse(data["enabled"])
        self.assertEqual(len(data["devices"]), 1)
        self.assertTrue(data["devices"][0]["is_self"])
        self.assertAlmostEqual(data["summary"]["power_total_w"], 12.5, places=2)
        self.assertIn("history", data)

    def test_peer_add_list_remove(self):
        status, res = self._call("/api/peers", "POST", {"address": "10.1.2.3:8770"})
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        key = res["peer"]["key"]

        _, cluster = self._call("/api/cluster")
        self.assertEqual(len(cluster["devices"]), 2)
        peer = [d for d in cluster["devices"] if not d["is_self"]][0]
        self.assertEqual((peer["ip"], peer["port"], peer["online"]), ("10.1.2.3", 8770, False))

        status, res = self._call("/api/peers", "DELETE", {"key": key})
        self.assertEqual((status, res["ok"]), (200, True))
        status, _ = self._call("/api/peers", "DELETE", {"key": key})
        self.assertEqual(status, 404)

    def test_peer_rejects_self_and_bad_input(self):
        status, res = self._call("/api/peers", "POST", {"host": "127.0.0.1", "port": self.port})
        self.assertEqual(status, 400)
        self.assertFalse(res["ok"])
        status, _ = self._call("/api/peers", "POST", {"address": "bad host!!"})
        self.assertEqual(status, 400)

    def test_scan_validation(self):
        status, res = self._call("/api/scan", "POST", {"cidr": "300.1.1.0/24"})
        self.assertEqual(status, 400)
        self.assertFalse(res["ok"])
        status, res = self._call("/api/scan", "POST", {"cidr": "10.0.0.0/8"})
        self.assertEqual(status, 400)
        self.assertIn("最多", res["error"])

    def test_info_exposes_lan_fields(self):
        _, info = self._call("/api/info")
        self.assertEqual(info["lan_enabled"], False)
        self.assertTrue(info["node_id"])
        self.assertEqual(info["app"], "PowerLens")


class DiscoveryIntegrationTests(unittest.TestCase):
    """两个完整实例（独立节点 ID、独立 HTTP 端口）通过 UDP 广播互相发现并聚合。"""

    def test_two_nodes_discover_each_other(self):
        udp_port = free_udp_port()
        homes = [tempfile.mkdtemp(prefix="powerlens-node-a-"), tempfile.mkdtemp(prefix="powerlens-node-b-")]
        collectors, httpds, lans = [], [], []
        try:
            for idx, (home_dir, name) in enumerate(zip(homes, ("NodeA", "NodeB"))):
                with home(home_dir):
                    collector = Collector(interval=1.0)
                    collector.latest = fake_snapshot(10.0 + idx * 5, "estimated", 20.0 + idx * 10, 2.0, 8.0)
                    httpd = PowerLensServer(("127.0.0.1", 0), collector)
                    port = httpd.server_address[1]
                    lan = LanManager(collector, port, node_name=name, udp_port=udp_port, enabled=True)
                    httpd.lan = lan
                    threading.Thread(target=httpd.serve_forever, daemon=True).start()
                    lan.start()
                    collectors.append(collector), httpds.append(httpd), lans.append(lan)
            ports = [h.server_address[1] for h in httpds]

            deadline = time.time() + 12.0
            ok = False
            while time.time() < deadline:
                clusters = [lan.cluster() for lan in lans]
                if all(c["summary"]["devices_online"] == 2 for c in clusters):
                    ok = True
                    break
                time.sleep(0.25)
            self.assertTrue(ok, "两台设备未能在 12 秒内互相发现")

            cluster = lans[0].cluster()
            self.assertEqual(cluster["summary"]["devices_total"], 2)
            self.assertAlmostEqual(cluster["summary"]["power_total_w"], 25.0, places=2)
            self.assertAlmostEqual(cluster["summary"]["today_wh"], 2.0, places=2)
            peer_ports = sorted(d["port"] for d in cluster["devices"] if not d["is_self"])
            self.assertEqual(peer_ports, [ports[1]])
            self.assertEqual(cluster["devices"][0]["is_self"], True)
            self.assertEqual(cluster["devices"][0]["name"], "NodeA")
            self.assertIsNone(cluster["udp_error"])
            self.assertGreaterEqual(len(cluster["history"]), 1)
        finally:
            for lan in lans:
                lan.stop()
            for httpd in httpds:
                httpd.shutdown()
            for c in collectors:
                c.stop()


if __name__ == "__main__":
    unittest.main()

class SameHostDiscoveryTests(unittest.TestCase):
    """同机多实例：信标经网卡广播返回（源地址为本机 IP）时应改用回环地址拉取。"""

    def test_beacon_from_own_nic_ip_maps_to_loopback(self):
        with home(tempfile.mkdtemp(prefix="powerlens-samehost-")):
            lan = LanManager(Collector(interval=1.0), 8799, node_name="Local", udp_port=free_udp_port(), enabled=False)
            lan._own_ips = {"127.0.0.1", "192.168.50.10"}
            base = {"app": "PowerLens", "name": "Peer", "http_port": 8811, "platform": "linux"}
            lan._on_beacon(dict(base, node_id="peer-same-host"), "192.168.50.10")
            lan._on_beacon(dict(base, node_id="peer-remote", http_port=8812), "192.168.50.77")
            self.assertEqual(lan._peers["peer-same-host"]["ip"], "127.0.0.1")
            self.assertEqual(lan._peers["peer-remote"]["ip"], "192.168.50.77")
            # 后续若直接收到回环信标，也不应把已升级的地址改回去
            lan._on_beacon(dict(base, node_id="peer-same-host"), "127.0.0.1")
            self.assertEqual(lan._peers["peer-same-host"]["ip"], "127.0.0.1")
