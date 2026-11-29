"""Live interface monitoring, bandwidth telemetry, health probes, and bound socket helpers."""

from __future__ import annotations

import asyncio
import socket
import ssl
import time
from collections import deque
from typing import Any

from ..config import AppConfig
from ..models import NetworkInterface, PlatformDiagnostics
from ..platform.base import PlatformBackend


class InterfaceManager:
    """Maintains live interface state, bandwidth rates, latency probes, and socket creation."""

    def __init__(self, backend: PlatformBackend, config: AppConfig) -> None:
        self.backend = backend
        self.config = config
        self._interfaces: dict[str, NetworkInterface] = {}
        self._ordered_ids: list[str] = []
        self._prev_os_io: dict[str, tuple[int, int, float]] = {}
        self._prev_proxy_io: dict[str, tuple[int, int, float]] = {}
        self._proxy_totals: dict[str, list[int]] = {}  # id -> [rx, tx]
        self._active_conns: dict[str, int] = {}
        self._total_conns: dict[str, int] = {}
        self._failed_conns: dict[str, int] = {}
        self._cooldowns: dict[str, float] = {}
        self._latencies: dict[str, float | None] = {}
        self._jitters: dict[str, float | None] = {}
        self._has_internet: dict[str, bool] = {}
        self.history: deque[dict[str, Any]] = deque(maxlen=90)
        self._diagnostics: PlatformDiagnostics | None = None
        self._running = False
        self._tasks: list[asyncio.Task[None]] = []
        self._tick_count = 0

    def get_interfaces(self) -> list[NetworkInterface]:
        return [self._interfaces[i] for i in self._ordered_ids if i in self._interfaces]

    def get_interface(self, iface_id: str) -> NetworkInterface | None:
        return self._interfaces.get(iface_id)

    def get_diagnostics(self) -> PlatformDiagnostics | None:
        return self._diagnostics

    def update_interface_pref(
        self, iface_id: str, role: str | None = None, weight: int | None = None
    ) -> NetworkInterface | None:
        pref = self.config.set_interface_pref(
            iface_id,
            role=role,  # type: ignore[arg-type]
            weight=weight,
        )
        self.config.save()
        iface = self._interfaces.get(iface_id)
        if iface is not None:
            iface.role = pref.role
            iface.weight = pref.weight
        return iface

    def record_connection_start(self, iface_id: str) -> None:
        self._active_conns[iface_id] = self._active_conns.get(iface_id, 0) + 1
        self._total_conns[iface_id] = self._total_conns.get(iface_id, 0) + 1
        if iface_id in self._interfaces:
            self._interfaces[iface_id].active_connections = self._active_conns[iface_id]
            self._interfaces[iface_id].total_connections = self._total_conns[iface_id]

    def record_connection_end(self, iface_id: str) -> None:
        cur = max(0, self._active_conns.get(iface_id, 0) - 1)
        self._active_conns[iface_id] = cur
        if iface_id in self._interfaces:
            self._interfaces[iface_id].active_connections = cur

    def record_proxy_bytes(self, iface_id: str, rx_bytes: int = 0, tx_bytes: int = 0) -> None:
        tot = self._proxy_totals.setdefault(iface_id, [0, 0])
        tot[0] += rx_bytes
        tot[1] += tx_bytes
        if iface_id in self._interfaces:
            self._interfaces[iface_id].proxy_rx_total = tot[0]
            self._interfaces[iface_id].proxy_tx_total = tot[1]

    def mark_interface_failed(self, iface_id: str) -> None:
        self._failed_conns[iface_id] = self._failed_conns.get(iface_id, 0) + 1
        until = time.monotonic() + 5.0
        self._cooldowns[iface_id] = until
        if iface_id in self._interfaces:
            self._interfaces[iface_id].failed_connections = self._failed_conns[iface_id]
            self._interfaces[iface_id].cooldown_until = until

    def mark_interface_success(self, iface_id: str) -> None:
        self._cooldowns[iface_id] = 0.0
        if iface_id in self._interfaces:
            self._interfaces[iface_id].cooldown_until = 0.0
            self._interfaces[iface_id].has_internet = True

    async def refresh_interfaces(self) -> list[NetworkInterface]:
        loop = asyncio.get_running_loop()
        fresh = await loop.run_in_executor(None, self.backend.list_interfaces)
        new_map: dict[str, NetworkInterface] = {}
        new_order: list[str] = []

        for item in fresh:
            prev = self._interfaces.get(item.id)
            tot = self._proxy_totals.setdefault(item.id, [0, 0])
            item.active_connections = self._active_conns.get(item.id, 0)
            item.total_connections = self._total_conns.get(item.id, 0)
            item.failed_connections = self._failed_conns.get(item.id, 0)
            item.cooldown_until = self._cooldowns.get(item.id, 0.0)
            item.proxy_rx_total = tot[0]
            item.proxy_tx_total = tot[1]
            if item.id in self._latencies:
                item.latency_ms = self._latencies[item.id]
            elif prev:
                item.latency_ms = prev.latency_ms
            if item.id in self._jitters:
                item.jitter_ms = self._jitters[item.id]
            elif prev:
                item.jitter_ms = prev.jitter_ms
            if item.id in self._has_internet and item.is_routable:
                item.has_internet = self._has_internet[item.id]
            if prev:
                item.rx_bps = prev.rx_bps
                item.tx_bps = prev.tx_bps
                item.proxy_rx_bps = prev.proxy_rx_bps
                item.proxy_tx_bps = prev.proxy_tx_bps
            new_map[item.id] = item
            new_order.append(item.id)

        self._interfaces = new_map
        self._ordered_ids = new_order
        self._diagnostics = await loop.run_in_executor(
            None, self.backend.get_diagnostics, fresh
        )
        return fresh

    async def sample_bandwidth(self) -> None:
        loop = asyncio.get_running_loop()
        io_counters = await loop.run_in_executor(None, self.backend.get_io_counters)
        now = time.monotonic()

        total_rx_bps = 0.0
        total_tx_bps = 0.0
        total_proxy_rx_bps = 0.0
        total_proxy_tx_bps = 0.0
        per_iface_snapshot: dict[str, dict[str, float]] = {}

        for iface_id, iface in self._interfaces.items():
            # OS-wide interface counters
            if iface_id in io_counters:
                rx_tot, tx_tot = io_counters[iface_id]
                iface.rx_bytes_total = rx_tot
                iface.tx_bytes_total = tx_tot
                prev_os = self._prev_os_io.get(iface_id)
                if prev_os is not None:
                    dt = now - prev_os[2]
                    if dt > 0.05:
                        rx_delta = max(0, rx_tot - prev_os[0])
                        tx_delta = max(0, tx_tot - prev_os[1])
                        iface.rx_bps = rx_delta / dt
                        iface.tx_bps = tx_delta / dt
                self._prev_os_io[iface_id] = (rx_tot, tx_tot, now)

            # DoubleWiFi engine counters
            ptot = self._proxy_totals.get(iface_id, [0, 0])
            prev_p = self._prev_proxy_io.get(iface_id)
            if prev_p is not None:
                dt = now - prev_p[2]
                if dt > 0.05:
                    iface.proxy_rx_bps = max(0, ptot[0] - prev_p[0]) / dt
                    iface.proxy_tx_bps = max(0, ptot[1] - prev_p[1]) / dt
            self._prev_proxy_io[iface_id] = (ptot[0], ptot[1], now)

            if iface.is_routable and iface.role != "disabled":
                total_rx_bps += iface.rx_bps
                total_tx_bps += iface.tx_bps
                total_proxy_rx_bps += iface.proxy_rx_bps
                total_proxy_tx_bps += iface.proxy_tx_bps

            per_iface_snapshot[iface_id] = {
                "rx_bps": round(iface.rx_bps, 1),
                "tx_bps": round(iface.tx_bps, 1),
                "proxy_rx_bps": round(iface.proxy_rx_bps, 1),
                "proxy_tx_bps": round(iface.proxy_tx_bps, 1),
            }

        self.history.append(
            {
                "ts": time.time(),
                "total_rx_bps": round(total_rx_bps, 1),
                "total_tx_bps": round(total_tx_bps, 1),
                "proxy_rx_bps": round(total_proxy_rx_bps, 1),
                "proxy_tx_bps": round(total_proxy_tx_bps, 1),
                "interfaces": per_iface_snapshot,
            }
        )

    async def probe_interface_latency(self, iface: NetworkInterface) -> None:
        if not iface.is_routable:
            self._has_internet[iface.id] = False
            self._latencies[iface.id] = None
            iface.has_internet = False
            iface.latency_ms = None
            return

        t0 = time.monotonic()
        try:
            reader, writer = await self.open_bound_connection(
                iface,
                self.config.health_probe_host,
                self.config.health_probe_port,
                timeout=2.8,
            )
            ms = round((time.monotonic() - t0) * 1000.0, 1)
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
            except Exception:
                pass

            prev_lat = self._latencies.get(iface.id)
            if prev_lat is not None:
                self._jitters[iface.id] = round(abs(ms - prev_lat), 1)
            self._latencies[iface.id] = ms
            self._has_internet[iface.id] = True
            iface.latency_ms = ms
            iface.jitter_ms = self._jitters.get(iface.id)
            iface.has_internet = True
        except Exception:
            self._has_internet[iface.id] = False
            self._latencies[iface.id] = None
            iface.has_internet = False
            iface.latency_ms = None

    async def open_bound_connection(
        self,
        iface: NetworkInterface,
        host: str,
        port: int,
        timeout: float = 4.5,
        ssl_ctx: ssl.SSLContext | None = None,
        server_hostname: str | None = None,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open a TCP (or TLS) connection explicitly bound to the given network interface."""
        loop = asyncio.get_running_loop()

        # Prefer IPv4 when binding to an IPv4 interface address
        family = socket.AF_INET if iface.ipv4 else socket.AF_UNSPEC
        try:
            infos = await asyncio.wait_for(
                loop.getaddrinfo(host, port, family=family, type=socket.SOCK_STREAM),
                timeout=timeout,
            )
        except Exception:
            if family == socket.AF_INET:
                infos = await asyncio.wait_for(
                    loop.getaddrinfo(host, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM),
                    timeout=timeout,
                )
            else:
                raise

        if not infos:
            raise OSError(f"Could not resolve {host}:{port}")

        last_err: Exception | None = None
        for af, socktype, proto, _, sockaddr in infos:
            sock: socket.socket | None = None
            try:
                sock = socket.socket(af, socktype, proto)
                sock.setblocking(False)
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
                if af == socket.AF_INET:
                    self.backend.bind_socket_to_interface(sock, iface)
                await asyncio.wait_for(loop.sock_connect(sock, sockaddr), timeout=timeout)
                if ssl_ctx is not None:
                    reader, writer = await asyncio.wait_for(
                        asyncio.open_connection(
                            sock=sock,
                            ssl=ssl_ctx,
                            server_hostname=server_hostname or host,
                        ),
                        timeout=timeout,
                    )
                else:
                    reader, writer = await asyncio.open_connection(sock=sock)
                return reader, writer
            except Exception as exc:
                last_err = exc
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

        assert last_err is not None
        raise last_err

    async def _telemetry_loop(self) -> None:
        while self._running:
            try:
                if self._tick_count % 3 == 0:
                    await self.refresh_interfaces()
                await self.sample_bandwidth()
                self._tick_count += 1
            except Exception:
                pass
            await asyncio.sleep(1.0)

    async def _health_loop(self) -> None:
        while self._running:
            try:
                ifaces = [
                    i
                    for i in self.get_interfaces()
                    if i.is_routable and i.role != "disabled"
                ]
                if ifaces:
                    await asyncio.gather(
                        *(self.probe_interface_latency(i) for i in ifaces),
                        return_exceptions=True,
                    )
            except Exception:
                pass
            await asyncio.sleep(max(2.0, float(self.config.health_interval_sec)))

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        await self.refresh_interfaces()
        self._tasks = [
            asyncio.create_task(self._telemetry_loop(), name="dw-telemetry"),
            asyncio.create_task(self._health_loop(), name="dw-health"),
        ]

    async def stop(self) -> None:
        self._running = False
        for t in self._tasks:
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
