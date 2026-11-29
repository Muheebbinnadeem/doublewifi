"""Integration tests for TurboDownloader multi-segment Range downloads & failover."""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import unittest
from pathlib import Path

from doublewifi.config import AppConfig
from doublewifi.engine.balancer import LoadBalancer
from doublewifi.engine.downloader import TurboDownloader
from doublewifi.models import NetworkInterface
from tests.test_proxy import DummyBackend, RecordingInterfaceManager


class FlakyInterfaceManager(RecordingInterfaceManager):
    def __init__(self, backend, config):
        super().__init__(backend, config, fail_iface=None)
        self.fail_once_per_iface = True
        self._failed_once = False

    async def open_bound_connection(self, iface, host, port, timeout=4.5, ssl_ctx=None, server_hostname=None):
        # Simulate one mid-stream connection refusal on wlan0 during segment download
        if self.fail_once_per_iface and iface.id == "wlan0" and len(self.routed_log) >= 2 and not self._failed_once:
            self._failed_once = True
            raise ConnectionError("Transient Wi-Fi drop")
        self.routed_log.append(iface.id)
        return await asyncio.open_connection(host, port)


class TestTurboDownloader(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        # 640 KB deterministic payload (> 256 KB threshold so Range splitting activates!)
        self.payload = os.urandom(640 * 1024)
        self.expected_sha = hashlib.sha256(self.payload).hexdigest()

        async def handle_http(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                raw = await reader.readuntil(b"\r\n\r\n")
                lines = raw.decode("latin-1").split("\r\n")
                range_hdr = None
                for l in lines[1:]:
                    if l.lower().startswith("range:"):
                        range_hdr = l.split(":", 1)[1].strip()
                total = len(self.payload)

                if range_hdr and range_hdr.startswith("bytes="):
                    spec = range_hdr[len("bytes=") :]
                    s_str, e_str = spec.split("-", 1)
                    start = int(s_str)
                    end = int(e_str) if e_str else total - 1
                    chunk = self.payload[start : end + 1]
                    hdr = (
                        "HTTP/1.1 206 Partial Content\r\n"
                        f"Content-Length: {len(chunk)}\r\n"
                        f"Content-Range: bytes {start}-{end}/{total}\r\n"
                        "Accept-Ranges: bytes\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode("latin-1")
                    writer.write(hdr + chunk)
                else:
                    hdr = (
                        "HTTP/1.1 200 OK\r\n"
                        f"Content-Length: {total}\r\n"
                        "Accept-Ranges: bytes\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode("latin-1")
                    writer.write(hdr + self.payload)
                await writer.drain()
            finally:
                writer.close()

        self.srv = await asyncio.start_server(handle_http, "127.0.0.1", 0)
        self.port = self.srv.sockets[0].getsockname()[1]

    async def asyncTearDown(self) -> None:
        self.srv.close()
        await self.srv.wait_closed()

    async def test_parallel_multi_interface_download_and_failover(self) -> None:
        ifaces = [
            NetworkInterface(
                id="wlan0",
                display_name="wlan0",
                is_up=True,
                has_internet=True,
                ipv4="127.0.0.1",
                gateway="127.0.0.1",
                role="active",
                weight=5,
            ),
            NetworkInterface(
                id="wlan1",
                display_name="wlan1",
                is_up=True,
                has_internet=True,
                ipv4="127.0.0.1",
                gateway="127.0.0.1",
                role="active",
                weight=5,
            ),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = AppConfig(download_dir=tmpdir)
            backend = DummyBackend(cfg, ifaces)
            mgr = FlakyInterfaceManager(backend, cfg)
            await mgr.refresh_interfaces()
            dl = TurboDownloader(cfg, mgr, LoadBalancer())

            task = dl.start_download(
                url=f"http://127.0.0.1:{self.port}/ubuntu-test.iso",
                threads=4,
                save_dir=tmpdir,
            )

            for _ in range(100):
                if task.status in ("completed", "failed"):
                    break
                await asyncio.sleep(0.05)

            self.assertEqual(task.status, "completed", msg=task.error)
            self.assertTrue(task.supports_range)
            self.assertEqual(task.downloaded_bytes, len(self.payload))
            self.assertGreater(task.per_interface_bytes.get("wlan0", 0), 0)
            self.assertGreater(task.per_interface_bytes.get("wlan1", 0), 0)

            out_bytes = Path(task.save_path).read_bytes()
            self.assertEqual(hashlib.sha256(out_bytes).hexdigest(), self.expected_sha)


if __name__ == "__main__":
    unittest.main()
