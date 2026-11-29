"""Integration tests for DoubleWiFiApp and WebControlServer REST/SSE/Static endpoints."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from doublewifi.config import AppConfig
from doublewifi.models import NetworkInterface
from doublewifi.web.server import DoubleWiFiApp
from tests.test_proxy import DummyBackend


async def http_request(port: int, method: str, path: str, body: dict | None = None):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    req = (
        f"{method} {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(payload)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("latin-1") + payload
    writer.write(req)
    await writer.drain()
    raw = await reader.read()
    writer.close()
    head, _, resp_body = raw.partition(b"\r\n\r\n")
    status_code = int(head.decode("latin-1").split("\r\n")[0].split(" ")[1])
    return status_code, resp_body


class TestWebAPI(unittest.IsolatedAsyncioTestCase):
    async def test_web_endpoints_and_static_security(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": tmpdir, "APPDATA": tmpdir}):
                cfg = AppConfig(
                    web_host="127.0.0.1",
                    web_port=0,
                    socks_port=0,
                    http_port=0,
                    proxy_enabled=False,
                    download_dir=tmpdir,
                )
                ifaces = [
                    NetworkInterface(
                        id="wlan0",
                        display_name="wlan0",
                        is_up=True,
                        has_internet=True,
                        ipv4="127.0.0.1",
                        gateway="127.0.0.1",
                    )
                ]
                app = DoubleWiFiApp(config=cfg, backend=DummyBackend(cfg, ifaces))
                app.iface_mgr.probe_interface_latency = lambda iface: asyncio.sleep(0)  # type: ignore[method-assign]
                await app.start()
                port = app.web_server.port

                try:
                    code, body = await http_request(port, "GET", "/")
                    self.assertEqual(code, 200)
                    self.assertIn(b"DoubleWiFi", body)

                    code, _ = await http_request(port, "GET", "/static/styles.css")
                    self.assertEqual(code, 200)

                    code, _ = await http_request(port, "GET", "/static/../../pyproject.toml")
                    self.assertEqual(code, 404)

                    code, body = await http_request(port, "GET", "/api/state")
                    self.assertEqual(code, 200)
                    state = json.loads(body.decode("utf-8"))
                    self.assertEqual(state["interfaces"][0]["id"], "wlan0")

                    code, body = await http_request(
                        port,
                        "POST",
                        "/api/interfaces/update",
                        {"id": "wlan0", "role": "backup", "weight": 9},
                    )
                    self.assertEqual(code, 200)
                    updated = json.loads(body.decode("utf-8"))["interface"]
                    self.assertEqual(updated["role"], "backup")
                    self.assertEqual(updated["weight"], 9)

                    # Verify SSE streams at least one snapshot event
                    r, w = await asyncio.open_connection("127.0.0.1", port)
                    w.write(b"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                    await w.drain()
                    hdr = await r.readuntil(b"\r\n\r\n")
                    self.assertIn(b"text/event-stream", hdr)
                    line = await asyncio.wait_for(r.readline(), timeout=3.0)
                    self.assertTrue(line.startswith(b"data: "))
                    w.close()
                finally:
                    await app.stop()


if __name__ == "__main__":
    unittest.main()
