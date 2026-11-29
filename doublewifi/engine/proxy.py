"""Async dual-protocol SOCKS5 & HTTP/HTTPS load-balancing proxy server."""

from __future__ import annotations

import asyncio
import socket
import struct
import time
from collections import deque
from urllib.parse import urlsplit

from ..config import AppConfig
from ..models import NetworkInterface, ProxyConnectionEvent
from .balancer import LoadBalancer
from .health import InterfaceManager

_BUF_SIZE = 65536


def _parse_host_port(target: str, default_port: int) -> tuple[str, int]:
    target = target.strip()
    if target.startswith("["):
        end = target.find("]")
        if end != -1:
            host = target[1:end]
            rest = target[end + 1 :]
            if rest.startswith(":"):
                return host, int(rest[1:])
            return host, default_port
    if ":" in target:
        host, port_s = target.rsplit(":", 1)
        return host, int(port_s)
    return target, default_port


class MultiWanProxyServer:
    """Listens on SOCKS5 & HTTP ports and distributes outbound TCP flows across interfaces."""

    def __init__(
        self,
        config: AppConfig,
        iface_mgr: InterfaceManager,
        balancer: LoadBalancer,
    ) -> None:
        self.config = config
        self.iface_mgr = iface_mgr
        self.balancer = balancer
        self._servers: list[asyncio.AbstractServer] = []
        self._active_tasks: set[asyncio.Task[None]] = set()
        self.recent_events: deque[ProxyConnectionEvent] = deque(maxlen=100)
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        ports_started: set[int] = set()
        for port in (self.config.socks_port, self.config.http_port):
            if port <= 0 or port in ports_started:
                continue
            srv = await asyncio.start_server(
                self._handle_client_wrapper,
                host=self.config.bind_host,
                port=port,
                backlog=256,
            )
            self._servers.append(srv)
            ports_started.add(port)

    async def stop(self) -> None:
        self._running = False
        for srv in self._servers:
            srv.close()
        for srv in self._servers:
            try:
                await asyncio.wait_for(srv.wait_closed(), timeout=2.0)
            except Exception:
                pass
        self._servers.clear()
        for t in list(self._active_tasks):
            t.cancel()
        if self._active_tasks:
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
        self._active_tasks.clear()

    def _handle_client_wrapper(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.create_task(self._handle_client(reader, writer))
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)

    async def _connect_with_failover(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, NetworkInterface, float]:
        interfaces = self.iface_mgr.get_interfaces()
        candidates = self.balancer.pick_candidates(
            interfaces,
            strategy=self.config.strategy,
            auto_failover=self.config.auto_failover,
        )
        if not candidates:
            raise ConnectionError("No active/routable network interfaces available")

        last_err: Exception | None = None
        for iface in candidates:
            t0 = time.monotonic()
            try:
                r, w = await self.iface_mgr.open_bound_connection(
                    iface,
                    host,
                    port,
                    timeout=self.config.connect_timeout_sec,
                )
                lat_ms = round((time.monotonic() - t0) * 1000.0, 1)
                self.iface_mgr.mark_interface_success(iface.id)
                return r, w, iface, lat_ms
            except Exception as exc:
                last_err = exc
                self.iface_mgr.mark_interface_failed(iface.id)

        assert last_err is not None
        raise last_err

    async def _relay(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        remote_reader: asyncio.StreamReader,
        remote_writer: asyncio.StreamWriter,
        iface_id: str,
        event: ProxyConnectionEvent,
    ) -> None:
        async def pipe(
            src: asyncio.StreamReader,
            dst: asyncio.StreamWriter,
            is_download: bool,
        ) -> None:
            try:
                while True:
                    chunk = await src.read(_BUF_SIZE)
                    if not chunk:
                        break
                    dst.write(chunk)
                    await dst.drain()
                    n = len(chunk)
                    if is_download:
                        event.bytes_rx += n
                        self.iface_mgr.record_proxy_bytes(iface_id, rx_bytes=n)
                    else:
                        event.bytes_tx += n
                        self.iface_mgr.record_proxy_bytes(iface_id, tx_bytes=n)
            except (ConnectionError, asyncio.CancelledError, OSError):
                pass
            finally:
                try:
                    if dst.can_write_eof():
                        dst.write_eof()
                except Exception:
                    pass

        await asyncio.gather(
            pipe(client_reader, remote_writer, False),
            pipe(remote_reader, client_writer, True),
            return_exceptions=True,
        )

    @staticmethod
    def _close_writer(writer: asyncio.StreamWriter | None) -> None:
        if writer is None:
            return
        try:
            writer.close()
        except Exception:
            pass

    async def _handle_client(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        try:
            first_byte = await asyncio.wait_for(client_reader.readexactly(1), timeout=10.0)
        except Exception:
            self._close_writer(client_writer)
            return

        if first_byte == b"\x05":
            await self._handle_socks5(client_reader, client_writer)
        else:
            await self._handle_http(first_byte, client_reader, client_writer)

    async def _handle_socks5(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        remote_writer: asyncio.StreamWriter | None = None
        chosen_iface_id: str | None = None
        try:
            nmethods_b = await asyncio.wait_for(client_reader.readexactly(1), timeout=10.0)
            nmethods = nmethods_b[0]
            methods = await asyncio.wait_for(client_reader.readexactly(nmethods), timeout=10.0)
            if 0x00 not in methods:
                client_writer.write(b"\x05\xff")
                await client_writer.drain()
                return

            client_writer.write(b"\x05\x00")
            await client_writer.drain()

            header = await asyncio.wait_for(client_reader.readexactly(4), timeout=10.0)
            ver, cmd, _, atyp = header
            if ver != 0x05 or cmd != 0x01:
                client_writer.write(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
                await client_writer.drain()
                return

            if atyp == 0x01:
                raw_ip = await client_reader.readexactly(4)
                host = socket.inet_ntoa(raw_ip)
            elif atyp == 0x03:
                dlen = (await client_reader.readexactly(1))[0]
                host = (await client_reader.readexactly(dlen)).decode("utf-8", errors="replace")
            elif atyp == 0x04:
                raw_ip6 = await client_reader.readexactly(16)
                host = socket.inet_ntop(socket.AF_INET6, raw_ip6)
            else:
                client_writer.write(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
                await client_writer.drain()
                return

            port = struct.unpack("!H", await client_reader.readexactly(2))[0]

            try:
                remote_reader, remote_writer, chosen, lat_ms = await self._connect_with_failover(
                    host, port
                )
            except Exception as exc:
                self.recent_events.appendleft(
                    ProxyConnectionEvent(
                        timestamp=time.time(),
                        protocol="SOCKS5",
                        target=f"{host}:{port}",
                        interface_id="-",
                        status=f"failed ({type(exc).__name__})",
                    )
                )
                client_writer.write(b"\x05\x04\x00\x01\x00\x00\x00\x00\x00\x00")
                await client_writer.drain()
                return

            chosen_iface_id = chosen.id
            self.iface_mgr.record_connection_start(chosen_iface_id)

            client_writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            await client_writer.drain()

            ev = ProxyConnectionEvent(
                timestamp=time.time(),
                protocol="SOCKS5",
                target=f"{host}:{port}",
                interface_id=chosen_iface_id,
                status="connected",
                latency_ms=lat_ms,
            )
            self.recent_events.appendleft(ev)
            await self._relay(
                client_reader, client_writer, remote_reader, remote_writer, chosen_iface_id, ev
            )
            ev.status = "closed"
        except Exception:
            pass
        finally:
            if chosen_iface_id is not None:
                self.iface_mgr.record_connection_end(chosen_iface_id)
            self._close_writer(remote_writer)
            self._close_writer(client_writer)

    async def _handle_http(
        self,
        first_byte: bytes,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        remote_writer: asyncio.StreamWriter | None = None
        chosen_iface_id: str | None = None
        try:
            rest = await asyncio.wait_for(client_reader.readuntil(b"\r\n\r\n"), timeout=10.0)
        except Exception:
            self._close_writer(client_writer)
            return

        raw_headers = first_byte + rest
        try:
            header_text = raw_headers.decode("latin-1")
            lines = header_text.split("\r\n")
            request_line = lines[0]
            parts = request_line.split(" ", 2)
            if len(parts) < 3:
                self._close_writer(client_writer)
                return
            method, target, version = parts

            if method.upper() == "CONNECT":
                host, port = _parse_host_port(target, 443)
                try:
                    remote_reader, remote_writer, chosen, lat_ms = await self._connect_with_failover(
                        host, port
                    )
                except Exception as exc:
                    self.recent_events.appendleft(
                        ProxyConnectionEvent(
                            timestamp=time.time(),
                            protocol="HTTPS",
                            target=f"{host}:{port}",
                            interface_id="-",
                            status=f"failed ({type(exc).__name__})",
                        )
                    )
                    client_writer.write(
                        b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                    )
                    await client_writer.drain()
                    return

                chosen_iface_id = chosen.id
                self.iface_mgr.record_connection_start(chosen_iface_id)
                client_writer.write(
                    b"HTTP/1.1 200 Connection Established\r\nProxy-Agent: DoubleWiFi/1.0\r\n\r\n"
                )
                await client_writer.drain()

                ev = ProxyConnectionEvent(
                    timestamp=time.time(),
                    protocol="HTTPS",
                    target=f"{host}:{port}",
                    interface_id=chosen_iface_id,
                    status="connected",
                    latency_ms=lat_ms,
                )
                self.recent_events.appendleft(ev)
                await self._relay(
                    client_reader, client_writer, remote_reader, remote_writer, chosen_iface_id, ev
                )
                ev.status = "closed"
                return

            # Plain HTTP Proxy request: GET http://host/path HTTP/1.1
            parsed = urlsplit(target)
            if parsed.hostname:
                host = parsed.hostname
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                origin_path = parsed.path or "/"
                if parsed.query:
                    origin_path = f"{origin_path}?{parsed.query}"
            else:
                # Fallback to Host header if relative URI arrived
                host = ""
                port = 80
                origin_path = target or "/"
                for hline in lines[1:]:
                    if hline.lower().startswith("host:"):
                        host, port = _parse_host_port(hline.split(":", 1)[1].strip(), 80)
                        break
                if not host:
                    client_writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
                    await client_writer.drain()
                    return

            try:
                remote_reader, remote_writer, chosen, lat_ms = await self._connect_with_failover(
                    host, port
                )
            except Exception as exc:
                self.recent_events.appendleft(
                    ProxyConnectionEvent(
                        timestamp=time.time(),
                        protocol="HTTP",
                        target=f"{host}:{port}",
                        interface_id="-",
                        status=f"failed ({type(exc).__name__})",
                    )
                )
                client_writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                await client_writer.drain()
                return

            chosen_iface_id = chosen.id
            self.iface_mgr.record_connection_start(chosen_iface_id)

            rebuilt_lines = [f"{method} {origin_path} {version}"]
            has_host = False
            for hline in lines[1:]:
                if not hline:
                    continue
                lname = hline.split(":", 1)[0].strip().lower()
                if lname in ("proxy-connection", "connection"):
                    continue
                if lname == "host":
                    has_host = True
                rebuilt_lines.append(hline)
            if not has_host:
                rebuilt_lines.append(f"Host: {host}" if port == 80 else f"Host: {host}:{port}")
            rebuilt_lines.append("Connection: close")
            out_bytes = ("\r\n".join(rebuilt_lines) + "\r\n\r\n").encode("latin-1")

            remote_writer.write(out_bytes)
            await remote_writer.drain()

            ev = ProxyConnectionEvent(
                timestamp=time.time(),
                protocol="HTTP",
                target=f"{host}:{port}",
                interface_id=chosen_iface_id,
                status="connected",
                latency_ms=lat_ms,
                bytes_tx=len(out_bytes),
            )
            self.recent_events.appendleft(ev)
            self.iface_mgr.record_proxy_bytes(chosen_iface_id, tx_bytes=len(out_bytes))

            await self._relay(
                client_reader, client_writer, remote_reader, remote_writer, chosen_iface_id, ev
            )
            ev.status = "closed"
        except Exception:
            pass
        finally:
            if chosen_iface_id is not None:
                self.iface_mgr.record_connection_end(chosen_iface_id)
            self._close_writer(remote_writer)
            self._close_writer(client_writer)
