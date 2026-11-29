"""Per-interface and combined multi-interface download speed test engine."""

from __future__ import annotations

import asyncio
import ssl
import time
from typing import Any
from urllib.parse import urlsplit

from ..config import AppConfig
from ..models import NetworkInterface
from .health import InterfaceManager

_SSL_CTX = ssl.create_default_context()

DEFAULT_TEST_URLS = [
    "https://speed.cloudflare.com/__down?bytes=50000000",
    "https://proof.ovh.net/files/100Mb.dat",
]


class SpeedTester:
    """Benchmarks each interface individually and all active interfaces combined."""

    def __init__(self, config: AppConfig, iface_mgr: InterfaceManager) -> None:
        self.config = config
        self.iface_mgr = iface_mgr
        self._task: asyncio.Task[None] | None = None
        self.state: dict[str, Any] = {
            "status": "idle",
            "phase": "",
            "per_interface": {},
            "combined_mbps": 0.0,
            "combined_bytes": 0,
            "sum_individual_mbps": 0.0,
            "speedup_factor": 1.0,
            "started_at": None,
            "finished_at": None,
            "error": None,
        }

    def get_state(self) -> dict[str, Any]:
        return dict(self.state)

    def start_test(
        self, custom_url: str | None = None, duration_sec: float = 5.0
    ) -> bool:
        if self._task and not self._task.done():
            return False
        duration_sec = max(2.0, min(15.0, float(duration_sec)))
        self.state = {
            "status": "running",
            "phase": "initializing",
            "per_interface": {},
            "combined_mbps": 0.0,
            "combined_bytes": 0,
            "sum_individual_mbps": 0.0,
            "speedup_factor": 1.0,
            "started_at": time.time(),
            "finished_at": None,
            "error": None,
        }
        self._task = asyncio.create_task(self._run(custom_url, duration_sec))
        return True

    async def _stream_bytes_for_duration(
        self,
        iface: NetworkInterface,
        urls: list[str],
        duration_sec: float,
        counter: list[int],
    ) -> None:
        deadline = time.monotonic() + duration_sec
        for url in urls:
            if time.monotonic() >= deadline:
                return
            parts = urlsplit(url)
            host = parts.hostname
            if not host:
                continue
            is_https = parts.scheme == "https"
            port = parts.port or (443 if is_https else 80)
            path = parts.path or "/"
            if parts.query:
                path = f"{path}?{parts.query}"

            writer: asyncio.StreamWriter | None = None
            try:
                reader, writer = await self.iface_mgr.open_bound_connection(
                    iface,
                    host,
                    port,
                    timeout=5.0,
                    ssl_ctx=_SSL_CTX if is_https else None,
                    server_hostname=host,
                )
                req = (
                    f"GET {path} HTTP/1.1\r\n"
                    f"Host: {host}\r\n"
                    "User-Agent: DoubleWiFi-SpeedTest/1.0\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("latin-1")
                writer.write(req)
                await writer.drain()

                raw_hdr = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=6.0)
                status_line = raw_hdr.decode("latin-1").split("\r\n", 1)[0]
                if " 200 " not in status_line and " 206 " not in status_line:
                    continue

                while time.monotonic() < deadline:
                    rem = max(0.2, deadline - time.monotonic())
                    chunk = await asyncio.wait_for(reader.read(65536), timeout=min(4.0, rem + 0.5))
                    if not chunk:
                        break
                    counter[0] += len(chunk)
                    self.iface_mgr.record_proxy_bytes(iface.id, rx_bytes=len(chunk))
                return
            except Exception:
                continue
            finally:
                if writer is not None:
                    try:
                        writer.close()
                    except Exception:
                        pass

    async def _measure_single(
        self, iface: NetworkInterface, urls: list[str], duration_sec: float
    ) -> dict[str, Any]:
        counter = [0]
        t0 = time.monotonic()
        streams = [
            self._stream_bytes_for_duration(iface, urls, duration_sec, counter)
            for _ in range(2)
        ]
        await asyncio.gather(*streams, return_exceptions=True)
        elapsed = max(0.1, time.monotonic() - t0)
        mbps = round((counter[0] * 8.0) / (elapsed * 1_000_000.0), 2)
        return {
            "interface_id": iface.id,
            "display_name": iface.display_name,
            "bytes": counter[0],
            "mbps": mbps,
            "latency_ms": iface.latency_ms,
        }

    async def _run(self, custom_url: str | None, duration_sec: float) -> None:
        try:
            urls = [custom_url] if custom_url else list(DEFAULT_TEST_URLS)
            ifaces = [
                i
                for i in self.iface_mgr.get_interfaces()
                if i.is_routable and i.role == "active"
            ]
            if not ifaces:
                ifaces = [
                    i
                    for i in self.iface_mgr.get_interfaces()
                    if i.is_routable and i.role != "disabled"
                ]
            if not ifaces:
                raise ConnectionError("No active routable interfaces available.")

            sum_indiv = 0.0
            for iface in ifaces:
                self.state["phase"] = f"Testing {iface.display_name}"
                res = await self._measure_single(iface, urls, duration_sec)
                self.state["per_interface"][iface.id] = res
                sum_indiv += res["mbps"]
                self.state["sum_individual_mbps"] = round(sum_indiv, 2)

            self.state["phase"] = "Testing Combined Multi-WAN Throughput"
            per_iface_counters: dict[str, list[int]] = {i.id: [0] for i in ifaces}
            combined_tasks = []
            streams_per_iface = 2 if len(ifaces) >= 2 else 4
            for iface in ifaces:
                for _ in range(streams_per_iface):
                    combined_tasks.append(
                        self._stream_bytes_for_duration(
                            iface,
                            urls,
                            duration_sec + 1.0,
                            per_iface_counters[iface.id],
                        )
                    )

            t0 = time.monotonic()
            await asyncio.gather(*combined_tasks, return_exceptions=True)
            elapsed = max(0.1, time.monotonic() - t0)

            tot_bytes = sum(c[0] for c in per_iface_counters.values())
            combined_mbps = round((tot_bytes * 8.0) / (elapsed * 1_000_000.0), 2)
            best_single = max(
                (v["mbps"] for v in self.state["per_interface"].values()), default=0.0
            )
            speedup = round(combined_mbps / best_single, 2) if best_single > 0 else 1.0

            self.state["combined_bytes"] = tot_bytes
            self.state["combined_mbps"] = combined_mbps
            self.state["speedup_factor"] = speedup
            self.state["combined_breakdown"] = {
                k: round((v[0] * 8.0) / (elapsed * 1_000_000.0), 2)
                for k, v in per_iface_counters.items()
            }
            self.state["phase"] = "completed"
            self.state["status"] = "completed"
            self.state["finished_at"] = time.time()
        except Exception as exc:
            self.state["status"] = "failed"
            self.state["error"] = str(exc)
            self.state["finished_at"] = time.time()
