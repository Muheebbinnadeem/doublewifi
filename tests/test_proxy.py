"""Integration tests for MultiWanProxyServer (SOCKS5, HTTP CONNECT, plain HTTP, failover)."""

from __future__ import annotations

import asyncio
import struct
import unittest

from doublewifi.config import AppConfig
from doublewifi.engine.balancer import LoadBalancer
from doublewifi.engine.health import InterfaceManager
from doublewifi.engine.proxy import MultiWanProxyServer
from doublewifi.models import NetworkInterface, PlatformDiagnostics
from doublewifi.platform.base import PlatformBackend


class DummyBackend(PlatformBackend):
    def __init__(self, config: AppConfig, ifaces: list[NetworkInterface]) -> None:
        super().__init__(config)
        self._ifaces = ifaces

    def is_admin(self) -> bool:
        return False

    def list_interfaces(self) -> list[NetworkInterface]:
        return list(self._ifaces)

    def get_io_counters(self) -> dict[str, tuple[int, int]]:
        return {i.id: (0, 0) for i in self._ifaces}

    def scan_wifi(self, iface_id: str):
        return []

    def connect_wifi(self, iface_id: str, ssid: str, password: str | None = None):
        return False, "unused"

    def disconnect_wifi(self, iface_id: str):
        return False, "unused"

    def bind_socket_to_interface(self, sock, iface: NetworkInterface) -> None:
        return None

    def get_diagnostics(self, interfaces):
        return PlatformDiagnostics(
            os_name="TestOS",
            os_release="1.0",
            is_admin=False,
            wifi_adapter_count=1,
            active_wan_count=len(interfaces),
            single_card_multi_sta_supported=False,
            policy_routing_ready=True,
            ecmp_multipath_active=False,
            system_proxy_enabled=False,
        )

    def apply_multi_wan_routing(self, interfaces, enable_ecmp=False):
        return True, "ok"

    def restore_routing(self):
        return True, "ok"

    def set_interface_metric(self, iface_id, metric):
        return True, "ok"

    def get_system_proxy_status(self):
        return False, None

    def set_system_proxy(self, enable, socks_host="127.0.0.1", socks_port=1080, http_port=8080):
        return True, "ok"

    def launch_browser_with_proxy(self, socks_port, http_port, url=""):
        return True, "ok"

    def fix_simultaneous_connections(self):
        return True, "ok"


class RecordingInterfaceManager(InterfaceManager):
    def __init__(self, backend: PlatformBackend, config: AppConfig, fail_iface: str | None = None) -> None:
        super().__init__(backend, config)
        self.routed_log: list[str] = []
        self.fail_iface = fail_iface

    async def open_bound_connection(self, iface, host, port, timeout=4.5, ssl_ctx=None, server_hostname=None):
        if self.fail_iface and iface.id == self.fail_iface:
            raise ConnectionError(f"Simulated drop on {iface.id}")
        self.routed_log.append(iface.id)
        return await asyncio.open_connection(host, port)


class TestMultiWanProxy(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        async def handle_echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                first = await reader.read(4096)
                if first.startswith(b"GET /hello"):
                    body = b"hello-doublewifi"
                    resp = (
                        b"HTTP/1.1 200 OK\r\n"
                        + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                        + body
                    )
                    writer.write(resp)
                    await writer.drain()
                else:
                    writer.write(b"ECHO:" + first)
                    await writer.drain()
            finally:
                writer.close()

        self.target_srv = await asyncio.start_server(handle_echo, "127.0.0.1", 0)
        self.target_port = self.target_srv.sockets[0].getsockname()[1]

        self.ifaces = [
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
                id="eth0",
                display_name="eth0",
                is_up=True,
                has_internet=True,
                ipv4="127.0.0.1",
                gateway="127.0.0.1",
                role="active",
                weight=5,
            ),
        ]

    async def asyncTearDown(self) -> None:
        self.target_srv.close()
        await self.target_srv.wait_closed()

    async def _pick_free_ports(self):
        import socket as s

        ports = []
        for _ in range(2):
            sock = s.socket()
            sock.bind(("127.0.0.1", 0))
            ports.append(sock.getsockname()[1])
            sock.close()
        return ports[0], ports[1]

    async def test_socks5_balancing_and_http_connect_and_plain_http(self) -> None:
        socks_p, http_p = await self._pick_free_ports()
        cfg = AppConfig(bind_host="127.0.0.1", socks_port=socks_p, http_port=http_p)
        backend = DummyBackend(cfg, self.ifaces)
        mgr = RecordingInterfaceManager(backend, cfg)
        await mgr.refresh_interfaces()
        proxy = MultiWanProxyServer(cfg, mgr, LoadBalancer())
        await proxy.start()

        try:
            # 1) SOCKS5 connection #1
            for _ in range(4):
                r, w = await asyncio.open_connection("127.0.0.1", socks_p)
                w.write(b"\x05\x01\x00")
                await w.drain()
                self.assertEqual(await r.readexactly(2), b"\x05\x00")

                ip_bytes = bytes(map(int, "127.0.0.1".split(".")))
                w.write(b"\x05\x01\x00\x01" + ip_bytes + struct.pack("!H", self.target_port))
                await w.drain()
                rep = await r.readexactly(10)
                self.assertEqual(rep[:2], b"\x05\x00")

                w.write(b"ping")
                await w.drain()
                resp = await r.read(64)
                self.assertEqual(resp, b"ECHO:ping")
                w.close()

            # Both wlan0 and eth0 should have received traffic equally (2 + 2)
            self.assertEqual(mgr.routed_log.count("wlan0"), 2)
            self.assertEqual(mgr.routed_log.count("eth0"), 2)

            # 2) HTTP CONNECT tunnel
            r, w = await asyncio.open_connection("127.0.0.1", http_p)
            w.write(f"CONNECT 127.0.0.1:{self.target_port} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
            await w.drain()
            hdr = await r.readuntil(b"\r\n\r\n")
            self.assertIn(b"200 Connection Established", hdr)
            w.write(b"tunnel")
            await w.drain()
            self.assertEqual(await r.read(64), b"ECHO:tunnel")
            w.close()

            # 3) Plain HTTP proxy request
            r, w = await asyncio.open_connection("127.0.0.1", http_p)
            w.write(f"GET http://127.0.0.1:{self.target_port}/hello HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
            await w.drain()
            body = await r.read()
            self.assertIn(b"hello-doublewifi", body)
            w.close()
        finally:
            await proxy.stop()

    async def test_proxy_transparent_failover(self) -> None:
        socks_p, http_p = await self._pick_free_ports()
        cfg = AppConfig(bind_host="127.0.0.1", socks_port=socks_p, http_port=http_p)
        backend = DummyBackend(cfg, self.ifaces)
        # Force wlan0 to fail so proxy must automatically fall back to eth0
        mgr = RecordingInterfaceManager(backend, cfg, fail_iface="wlan0")
        await mgr.refresh_interfaces()
        proxy = MultiWanProxyServer(cfg, mgr, LoadBalancer())
        await proxy.start()

        try:
            r, w = await asyncio.open_connection("127.0.0.1", http_p)
            w.write(f"CONNECT 127.0.0.1:{self.target_port} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
            await w.drain()
            hdr = await r.readuntil(b"\r\n\r\n")
            self.assertIn(b"200 Connection Established", hdr)
            w.write(b"failover-ok")
            await w.drain()
            self.assertEqual(await r.read(64), b"ECHO:failover-ok")
            w.close()
            self.assertEqual(mgr.routed_log, ["eth0"])
        finally:
            await proxy.stop()


if __name__ == "__main__":
    unittest.main()
