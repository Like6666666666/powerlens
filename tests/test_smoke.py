"""冒烟测试：不依赖真实电表，验证采集链路、降级逻辑与 HTTP 接口。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from urllib.request import urlopen

os.environ.setdefault("POWERLENS_HOME", tempfile.mkdtemp(prefix="powerlens-test-"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from powerlens.collector import Collector  # noqa: E402
from powerlens.power.estimator import Estimator  # noqa: E402
from powerlens.power.rapl import RaplReader  # noqa: E402
from powerlens.server import PowerLensServer  # noqa: E402


class CollectorTests(unittest.TestCase):
    def test_two_samples_produce_full_payload(self):
        collector = Collector(interval=0.2)
        collector.sample_once()
        time.sleep(0.25)
        payload = collector.sample_once()

        for key in ("cpu", "memory", "disk", "network", "gpu", "thermal", "processes", "power", "host"):
            self.assertIn(key, payload)

        self.assertGreater(payload["memory"]["total_gb"], 0)
        self.assertGreaterEqual(payload["cpu"]["percent"], 0)
        self.assertIn(payload["power"]["mode"], ("measured", "hybrid", "estimated"))
        self.assertGreaterEqual(payload["power"]["total_w"], 0)
        self.assertIn("ts", payload)

        # 历史缓冲与逐核数据
        self.assertEqual(len(collector.history), 2)
        self.assertEqual(len(payload["cpu"]["per_core"]), payload["cpu"]["threads"])

    def test_interval_is_clamped(self):
        collector = Collector(interval=1.0)
        self.assertEqual(collector.set_interval(0.01), 0.5)
        self.assertEqual(collector.set_interval(99), 10.0)


class PowerTests(unittest.TestCase):
    def test_estimator_breakdown_sums_to_total(self):
        est = Estimator()
        metrics = {
            "cpu": {"percent": 42.0, "threads": 8, "freq_mhz": 3200, "freq_max_mhz": 4000, "model": "Test CPU"},
            "memory": {"used_gb": 6.0},
            "disk": {"read_mbps": 2.0, "write_mbps": 1.0},
            "network": {"up_mbps": 0.2, "down_mbps": 1.5},
            "gpu": {"available": False, "gpus": []},
        }
        result = est.estimate(metrics, has_battery=False)
        self.assertAlmostEqual(round(sum(result["breakdown"].values()), 2), result["total_w"], places=2)
        self.assertGreater(result["total_w"], 10)

    def test_rapl_degrades_gracefully(self):
        reading = RaplReader().read()
        self.assertIn("available", reading)
        self.assertIsInstance(reading["domains"], dict)


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.collector = Collector(interval=0.2)
        cls.collector.sample_once()
        cls.httpd = PowerLensServer(("127.0.0.1", 0), cls.collector)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.collector.stop()

    def _get(self, path: str) -> bytes:
        with urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as resp:
            return resp.read()

    def test_snapshot(self):
        payload = json.loads(self._get("/api/snapshot"))
        self.assertIn("power", payload)

    def test_info(self):
        info = json.loads(self._get("/api/info"))
        self.assertIn(info["fidelity"], ("measured", "hybrid", "estimated"))
        self.assertEqual(info["app"], "PowerLens")

    def test_history(self):
        payload = json.loads(self._get("/api/history?limit=5"))
        self.assertGreaterEqual(payload["count"], 1)

    def test_index_served(self):
        html = self._get("/").decode("utf-8")
        self.assertIn("PowerLens", html)

    def test_static_assets(self):
        self.assertGreater(len(self._get("/static/app.js")), 1000)
        self.assertGreater(len(self._get("/static/style.css")), 1000)

    def test_path_traversal_blocked(self):
        with self.assertRaises(Exception):
            self._get("/static/../../../../etc/passwd")


if __name__ == "__main__":
    unittest.main()
