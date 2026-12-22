"""内置 HTTP + SSE 服务：零依赖（标准库），给浏览器面板提供实时数据。

接口约定（也是原生端壳子接入的稳定协议）：
  GET  /api/snapshot        当前一次完整采样
  GET  /api/stream          text/event-stream，按采样节拍推送
  GET  /api/history?limit=  环形历史（默认全部，最多 1800 点）
  GET  /api/info            平台能力矩阵
  POST /api/interval        {"interval": 0.5~10}
  GET  /api/cluster         局域网设备列表 + 全域聚合（总功耗/性能）
  POST /api/peers           {"host":"192.168.1.5","port":8770} 手动添加设备
  DELETE /api/peers         {"key":"..."} 移除手动添加的设备
  POST /api/scan            {"cidr":"192.168.1.0/24"} 扫描网段并自动添加
"""
from __future__ import annotations

import json
import mimetypes
import os
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import config, platforms as pf
from .collector import Collector


class PowerLensServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, collector: Collector) -> None:
        super().__init__(address, Handler)
        self.collector = collector


class Handler(BaseHTTPRequestHandler):
    server_version = f"PowerLens/{config.VERSION}"
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------ 路由
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            return self._serve_file(os.path.join(config.web_dir(), "index.html"))
        if path == "/api/snapshot":
            return self._serve_json(self._snapshot(timeout=3.0))
        if path == "/api/history":
            limit = _int(query.get("limit", [None])[0], 0)
            return self._serve_json(self._history(limit))
        if path == "/api/info":
            return self._serve_json(self._info())
        if path == "/api/cluster":
            return self._serve_json(self._cluster())
        if path == "/api/stream":
            return self._stream()
        if path.startswith("/static/"):
            rel = path[len("/static/"):].replace("/", os.sep)
            return self._serve_file(os.path.join(config.web_dir(), rel))
        self.send_error(404, "Not Found")

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            payload = self._read_json()
        except ValueError:
            return self._serve_json({"ok": False, "error": "请求体不是合法 JSON"}, status=400)

        if path == "/api/interval":
            try:
                value = self.server.collector.set_interval(payload.get("interval", 1.0))
            except (ValueError, TypeError):
                return self._serve_json({"ok": False, "error": "interval 无效"}, status=400)
            return self._serve_json({"ok": True, "interval": value})

        if path == "/api/peers":
            lan = self._lan()
            if lan is None:
                return self._serve_json({"ok": False, "error": "局域网功能未初始化"}, status=503)
            if payload.get("address"):
                result = lan.add_manual_spec(str(payload["address"]))
            else:
                result = lan.add_manual(payload.get("host"), payload.get("port"))
            return self._serve_json(result, status=200 if result.get("ok") else 400)

        if path == "/api/scan":
            lan = self._lan()
            if lan is None:
                return self._serve_json({"ok": False, "error": "局域网功能未初始化"}, status=503)
            port = payload.get("port") or self.server.server_address[1]
            result = lan.scan(str(payload.get("cidr") or ""), port)
            return self._serve_json(result, status=200 if result.get("ok") else 400)

        self.send_error(404, "Not Found")

    def do_DELETE(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/api/peers":
            return self.send_error(404, "Not Found")
        try:
            payload = self._read_json()
        except ValueError:
            return self._serve_json({"ok": False, "error": "请求体不是合法 JSON"}, status=400)
        lan = self._lan()
        if lan is None:
            return self._serve_json({"ok": False, "error": "局域网功能未初始化"}, status=503)
        removed = lan.remove_manual(
            key=payload.get("key"), host=payload.get("host"), port=payload.get("port")
        )
        return self._serve_json({"ok": removed}, status=200 if removed else 404)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 65536:
            raise ValueError("body too large")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        payload = json.loads(raw or b"{}")
        if not isinstance(payload, dict):
            raise ValueError("body must be object")
        return payload

    def _lan(self):
        return getattr(self.server, "lan", None)

    # ------------------------------------------------------------ 数据
    def _snapshot(self, timeout: float = 3.0) -> dict:
        collector = self.server.collector
        if collector.latest is not None:
            return collector.latest
        # 服务刚起：等到第一帧再返回，避免前端空白
        deadline = threading.Event()
        for _ in range(int(timeout / 0.1)):
            if collector.latest is not None:
                break
            deadline.wait(0.1)
        return collector.latest or {"error": "sampling", "hint": "首帧尚未完成，请稍后重试"}

    def _history(self, limit: int) -> dict:
        points = list(self.server.collector.history)
        if limit and limit > 0:
            points = points[-limit:]
        return {"count": len(points), "interval": self.server.collector.interval, "points": points}

    def _info(self) -> dict:
        collector = self.server.collector
        caps = pf.capabilities()
        lan = self._lan()
        caps.update(
            app=config.APP_NAME,
            version=config.VERSION,
            interval=collector.interval,
            samples=collector.sample_count,
            price=config.ELECTRICITY_PRICE,
            tdp_override=config.TDP_OVERRIDE,
            node_id=lan.node_id if lan else None,
            lan_enabled=bool(lan and lan.enabled),
            lan_port=lan.udp_port if lan else None,
        )
        return caps

    def _cluster(self) -> dict:
        lan = self._lan()
        if lan is None:
            return {"enabled": False, "summary": {}, "devices": [], "history": [], "peers": []}
        return lan.cluster()

    # ------------------------------------------------------------ 响应
    def _serve_json(self, data: dict, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_file(self, path: str) -> None:
        web_root = os.path.realpath(config.web_dir())
        real = os.path.realpath(path)
        if not real.startswith(web_root) or not os.path.isfile(real):
            return self.send_error(404, "Not Found")
        ctype = mimetypes.guess_type(real)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(real, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _stream(self) -> None:
        collector = self.server.collector
        q = collector.subscribe()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            first = collector.latest
            if first is not None:
                self._sse_send(first)
            self.wfile.flush()

            while True:
                try:
                    payload = q.popleft() if q else _wait_queue(q, 15.0)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                self._sse_send(payload)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            collector.unsubscribe(q)

    def _sse_send(self, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str)
        self.wfile.write(f"data: {body}\n\n".encode("utf-8"))

    def log_message(self, fmt: str, *args) -> None:  # 静音访问日志
        if os.environ.get("POWERLENS_VERBOSE"):
            super().log_message(fmt, *args)


def _wait_queue(q, timeout: float):
    """deque 没有阻塞语义，用轮询做近似（采样 1s/次，15s 超时足够）。"""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if q:
            return q.popleft()
        time.sleep(0.05)
    raise queue.Empty


def _int(raw, default: int) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def serve(host: str, port: int, collector: Collector) -> PowerLensServer:
    httpd = PowerLensServer((host, port), collector)
    thread = threading.Thread(target=httpd.serve_forever, name="powerlens-http", daemon=True)
    thread.start()
    return httpd
