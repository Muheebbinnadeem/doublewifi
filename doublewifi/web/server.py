"""Zero-dependency async HTTP REST + SSE web server and application coordinator."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import signal
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from ..config import AppConfig
from ..engine import (
    InterfaceManager,
    LoadBalancer,
    MultiWanProxyServer,
    SpeedTester,
    TurboDownloader,
)
from ..platform import PlatformBackend, create_platform_backend

STATIC_DIR = Path(__file__).parent / "static"


class DoubleWiFiApp:
    """Coordinates platform backend, telemetry, balancer, proxy, downloader, and speedtest."""

    def __init__(self, config: AppConfig | None = None, backend: PlatformBackend | None = None) -> None:
        self.config = config or AppConfig.load()
        self.backend = backend or create_platform_backend(self.config)
        self.iface_mgr = InterfaceManager(self.backend, self.config)
        self.balancer = LoadBalancer()
        self.proxy = MultiWanProxyServer(self.config, self.iface_mgr, self.balancer)
        self.downloader = TurboDownloader(self.config, self.iface_mgr, self.balancer)
        self.speedtest = SpeedTester(self.config, self.iface_mgr)
        self.web_server = WebControlServer(self)

    def snapshot(self) -> dict[str, Any]:
        ifaces = self.iface_mgr.get_interfaces()
        diag = self.iface_mgr.get_diagnostics()
        total_rx = sum(i.rx_bps for i in ifaces if i.is_routable and i.role != "disabled")
        total_tx = sum(i.tx_bps for i in ifaces if i.is_routable and i.role != "disabled")
        proxy_rx = sum(i.proxy_rx_bps for i in ifaces if i.is_routable and i.role != "disabled")
        proxy_tx = sum(i.proxy_tx_bps for i in ifaces if i.is_routable and i.role != "disabled")
        active_conns = sum(i.active_connections for i in ifaces)

        return {
            "timestamp": time.time(),
            "totals": {
                "rx_bps": round(total_rx, 1),
                "tx_bps": round(total_tx, 1),
                "proxy_rx_bps": round(proxy_rx, 1),
                "proxy_tx_bps": round(proxy_tx, 1),
                "active_connections": active_conns,
                "active_wan_count": sum(
                    1 for i in ifaces if i.is_routable and i.role != "disabled"
                ),
            },
            "interfaces": [i.to_dict() for i in ifaces],
            "diagnostics": diag.to_dict() if diag else None,
            "config": {
                "web_host": self.config.web_host,
                "web_port": self.config.web_port,
                "bind_host": self.config.bind_host,
                "socks_port": self.config.socks_port,
                "http_port": self.config.http_port,
                "strategy": self.config.strategy,
                "proxy_enabled": self.config.proxy_enabled,
                "auto_failover": self.config.auto_failover,
                "download_dir": self.config.download_dir,
            },
            "proxy_running": self.proxy.is_running,
            "history": list(self.iface_mgr.history),
            "recent_events": [e.to_dict() for e in list(self.proxy.recent_events)[:40]],
            "downloads": self.downloader.list_tasks(),
            "speedtest": self.speedtest.get_state(),
        }

    async def start(self) -> None:
        await self.iface_mgr.start()
        if self.config.proxy_enabled:
            await self.proxy.start()
        await self.web_server.start()

    async def stop(self) -> None:
        await self.web_server.stop()
        await self.proxy.stop()
        await self.iface_mgr.stop()
        # Restore system proxy on clean exit if DoubleWiFi turned it on
        if self.config.system_state_backup:
            try:
                if "win_proxy" in self.config.system_state_backup or "linux_gnome_proxy" in self.config.system_state_backup:
                    self.backend.set_system_proxy(False)
            except Exception:
                pass
        self.backend.close()


class WebControlServer:
    """Minimal, fast asyncio HTTP server supporting REST JSON and SSE telemetry."""

    def __init__(self, app: DoubleWiFiApp) -> None:
        self.app = app
        self._server: asyncio.AbstractServer | None = None
        self._sse_clients: set[asyncio.Task[None]] = set()
        self._active_port: int = app.config.web_port

    @property
    def port(self) -> int:
        return self._active_port

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_conn,
            host=self.app.config.web_host,
            port=self.app.config.web_port,
            backlog=128,
        )
        sock = self._server.sockets[0]
        self._active_port = sock.getsockname()[1]

    async def stop(self) -> None:
        for t in list(self._sse_clients):
            t.cancel()
        if self._sse_clients:
            await asyncio.gather(*self._sse_clients, return_exceptions=True)
        self._sse_clients.clear()
        if self._server:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=2.0)
            except Exception:
                pass
            self._server = None

    @staticmethod
    async def _send_json(
        writer: asyncio.StreamWriter, status: int, data: Any
    ) -> None:
        body = json.dumps(data).encode("utf-8")
        reason = {
            200: "OK",
            400: "Bad Request",
            404: "Not Found",
            405: "Method Not Allowed",
            500: "Internal Server Error",
        }.get(status, "OK")
        headers = (
            f"HTTP/1.1 {status} {reason}\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n"
        ).encode("latin-1")
        writer.write(headers + body)
        await writer.drain()

    @staticmethod
    async def _send_bytes(
        writer: asyncio.StreamWriter, status: int, content_type: str, body: bytes
    ) -> None:
        reason = "OK" if status == 200 else "Not Found"
        headers = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-cache\r\n"
            "Connection: close\r\n\r\n"
        ).encode("latin-1")
        writer.write(headers + body)
        await writer.drain()

    async def _handle_sse(self, writer: asyncio.StreamWriter) -> None:
        headers = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: text/event-stream\r\n"
            "Cache-Control: no-cache\r\n"
            "Connection: keep-alive\r\n"
            "X-Accel-Buffering: no\r\n\r\n"
        ).encode("latin-1")
        writer.write(headers)
        await writer.drain()

        task = asyncio.current_task()
        if task:
            self._sse_clients.add(task)
        try:
            while True:
                payload = json.dumps(self.app.snapshot())
                writer.write(f"data: {payload}\n\n".encode("utf-8"))
                await writer.drain()
                await asyncio.sleep(1.0)
        except (ConnectionError, asyncio.CancelledError, OSError):
            pass
        finally:
            if task:
                self._sse_clients.discard(task)

    async def _handle_conn(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw_hdr = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
        except Exception:
            writer.close()
            return

        try:
            lines = raw_hdr.decode("latin-1").split("\r\n")
            req_line = lines[0].split(" ")
            if len(req_line) < 2:
                await self._send_json(writer, 400, {"error": "Malformed request"})
                return
            method, raw_target = req_line[0].upper(), req_line[1]

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            content_len = int(headers.get("content-length", "0") or "0")
            if content_len > 1_048_576:
                await self._send_json(writer, 400, {"error": "Payload too large"})
                return
            body_bytes = (
                await asyncio.wait_for(reader.readexactly(content_len), timeout=10.0)
                if content_len > 0
                else b""
            )

            parsed = urlsplit(raw_target)
            path = parsed.path
            query = parse_qs(parsed.query)

            if method == "GET" and path == "/api/events":
                await self._handle_sse(writer)
                return

            if method == "GET":
                await self._handle_get(path, query, writer)
            elif method == "POST":
                try:
                    payload = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
                except json.JSONDecodeError:
                    await self._send_json(writer, 400, {"error": "Invalid JSON"})
                    return
                await self._handle_post(path, payload, writer)
            else:
                await self._send_json(writer, 405, {"error": "Method not allowed"})
        except Exception as exc:
            try:
                await self._send_json(writer, 500, {"error": str(exc)})
            except Exception:
                pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _handle_get(
        self, path: str, query: dict[str, list[str]], writer: asyncio.StreamWriter
    ) -> None:
        loop = asyncio.get_running_loop()

        if path == "/api/health":
            await self._send_json(writer, 200, {"status": "ok"})
            return
        if path == "/api/state":
            await self._send_json(writer, 200, self.app.snapshot())
            return
        if path == "/api/wifi/scan":
            iface_id = (query.get("iface") or [""])[0].strip()
            if not iface_id:
                await self._send_json(writer, 400, {"error": "Missing iface parameter"})
                return
            nets = await loop.run_in_executor(None, self.app.backend.scan_wifi, iface_id)
            await self._send_json(
                writer, 200, {"iface_id": iface_id, "networks": [n.to_dict() for n in nets]}
            )
            return

        # Static files
        if path == "/" or path == "/index.html":
            file_path = STATIC_DIR / "index.html"
        elif path.startswith("/static/"):
            rel = unquote(path[len("/static/") :])
            file_path = (STATIC_DIR / rel).resolve()
            if not str(file_path).startswith(str(STATIC_DIR.resolve())):
                await self._send_bytes(writer, 404, "text/plain", b"Not Found")
                return
        else:
            await self._send_json(writer, 404, {"error": f"Unknown endpoint: {path}"})
            return

        if not file_path.exists() or not file_path.is_file():
            await self._send_bytes(writer, 404, "text/plain", b"Not Found")
            return

        ctype, _ = mimetypes.guess_type(str(file_path))
        if file_path.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif file_path.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif file_path.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        await self._send_bytes(
            writer, 200, ctype or "application/octet-stream", file_path.read_bytes()
        )

    async def _handle_post(
        self, path: str, payload: dict[str, Any], writer: asyncio.StreamWriter
    ) -> None:
        loop = asyncio.get_running_loop()

        if path == "/api/interfaces/refresh":
            await self.app.iface_mgr.refresh_interfaces()
            await self._send_json(writer, 200, {"ok": True, "state": self.app.snapshot()})
            return

        if path == "/api/interfaces/update":
            iface_id = str(payload.get("id") or "")
            role = payload.get("role")
            weight = payload.get("weight")
            updated = self.app.iface_mgr.update_interface_pref(iface_id, role=role, weight=weight)
            if not updated:
                await self._send_json(writer, 404, {"error": "Interface not found"})
                return
            await self._send_json(writer, 200, {"ok": True, "interface": updated.to_dict()})
            return

        if path == "/api/interfaces/metric":
            iface_id = str(payload.get("id") or "")
            metric = int(payload.get("metric", 50))
            ok, msg = await loop.run_in_executor(
                None, self.app.backend.set_interface_metric, iface_id, metric
            )
            await self.app.iface_mgr.refresh_interfaces()
            await self._send_json(writer, 200 if ok else 400, {"ok": ok, "message": msg})
            return

        if path == "/api/wifi/connect":
            iface_id = str(payload.get("iface_id") or "")
            ssid = str(payload.get("ssid") or "")
            password = payload.get("password")
            if not iface_id or not ssid:
                await self._send_json(writer, 400, {"error": "iface_id and ssid are required"})
                return
            ok, msg = await loop.run_in_executor(
                None, self.app.backend.connect_wifi, iface_id, ssid, password
            )
            await asyncio.sleep(0.5)
            await self.app.iface_mgr.refresh_interfaces()
            await self._send_json(writer, 200 if ok else 400, {"ok": ok, "message": msg})
            return

        if path == "/api/wifi/disconnect":
            iface_id = str(payload.get("iface_id") or "")
            ok, msg = await loop.run_in_executor(
                None, self.app.backend.disconnect_wifi, iface_id
            )
            await self.app.iface_mgr.refresh_interfaces()
            await self._send_json(writer, 200 if ok else 400, {"ok": ok, "message": msg})
            return

        if path == "/api/config":
            cfg = self.app.config
            if "strategy" in payload and payload["strategy"] in (
                "weighted_round_robin",
                "least_connections",
                "lowest_latency",
                "adaptive_speed",
                "failover_only",
            ):
                cfg.strategy = payload["strategy"]
            if "auto_failover" in payload:
                cfg.auto_failover = bool(payload["auto_failover"])
            if "download_dir" in payload and payload["download_dir"]:
                cfg.download_dir = str(payload["download_dir"])

            restart_proxy = False
            if "socks_port" in payload:
                new_s = int(payload["socks_port"])
                if new_s != cfg.socks_port:
                    cfg.socks_port = new_s
                    restart_proxy = True
            if "http_port" in payload:
                new_h = int(payload["http_port"])
                if new_h != cfg.http_port:
                    cfg.http_port = new_h
                    restart_proxy = True

            if "proxy_enabled" in payload:
                cfg.proxy_enabled = bool(payload["proxy_enabled"])

            cfg.save()

            if cfg.proxy_enabled and (restart_proxy or not self.app.proxy.is_running):
                await self.app.proxy.stop()
                await self.app.proxy.start()
            elif not cfg.proxy_enabled and self.app.proxy.is_running:
                await self.app.proxy.stop()

            await self._send_json(writer, 200, {"ok": True, "state": self.app.snapshot()})
            return

        if path == "/api/os/policy-routing":
            enable_ecmp = bool(payload.get("enable_ecmp", False))
            ifaces = self.app.iface_mgr.get_interfaces()
            ok, msg = await loop.run_in_executor(
                None, self.app.backend.apply_multi_wan_routing, ifaces, enable_ecmp
            )
            await self.app.iface_mgr.refresh_interfaces()
            await self._send_json(writer, 200 if ok else 400, {"ok": ok, "message": msg})
            return

        if path == "/api/os/restore-routing":
            ok, msg = await loop.run_in_executor(None, self.app.backend.restore_routing)
            await self.app.iface_mgr.refresh_interfaces()
            await self._send_json(writer, 200 if ok else 400, {"ok": ok, "message": msg})
            return

        if path == "/api/os/fix-simultaneous":
            ok, msg = await loop.run_in_executor(
                None, self.app.backend.fix_simultaneous_connections
            )
            await self.app.iface_mgr.refresh_interfaces()
            await self._send_json(writer, 200 if ok else 400, {"ok": ok, "message": msg})
            return

        if path == "/api/os/system-proxy":
            enable = bool(payload.get("enable", False))
            ok, msg = await loop.run_in_executor(
                None,
                self.app.backend.set_system_proxy,
                enable,
                self.app.config.bind_host,
                self.app.config.socks_port,
                self.app.config.http_port,
            )
            await self.app.iface_mgr.refresh_interfaces()
            await self._send_json(writer, 200 if ok else 400, {"ok": ok, "message": msg})
            return

        if path == "/api/os/launch-browser":
            url = str(payload.get("url") or "")
            ok, msg = await loop.run_in_executor(
                None,
                self.app.backend.launch_browser_with_proxy,
                self.app.config.socks_port,
                self.app.config.http_port,
                url,
            )
            await self._send_json(writer, 200 if ok else 400, {"ok": ok, "message": msg})
            return

        if path == "/api/downloads/start":
            url = str(payload.get("url") or "").strip()
            threads = int(payload.get("threads", 8))
            save_dir = payload.get("save_dir")
            filename = payload.get("filename")
            try:
                task = self.app.downloader.start_download(
                    url=url, threads=threads, save_dir=save_dir, filename=filename
                )
                await self._send_json(writer, 200, {"ok": True, "task": task.to_dict()})
            except ValueError as exc:
                await self._send_json(writer, 400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/downloads/cancel":
            task_id = str(payload.get("id") or "")
            ok = self.app.downloader.cancel_download(task_id)
            await self._send_json(writer, 200 if ok else 404, {"ok": ok})
            return

        if path == "/api/speedtest/start":
            custom_url = payload.get("url") or None
            duration = float(payload.get("duration_sec", 5.0))
            started = self.app.speedtest.start_test(custom_url=custom_url, duration_sec=duration)
            await self._send_json(
                writer,
                200 if started else 400,
                {"ok": started, "message": "Speed test started" if started else "Test already running"},
            )
            return

        await self._send_json(writer, 404, {"error": f"Unknown endpoint: {path}"})
