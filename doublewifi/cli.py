"""Command-line interface and daily-life launcher for DoubleWiFi."""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import signal
import subprocess
import sys
import urllib.request
import webbrowser

from . import __version__
from .config import AppConfig
from .platform import create_platform_backend
from .web import DoubleWiFiApp


def open_dashboard_window(url: str) -> None:
    """Open the dashboard in a clean app-style Chromium/Edge window, or default browser."""
    if sys.platform.startswith("win"):
        candidates = [
            os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
            os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        ]
        for exe in candidates:
            if os.path.exists(exe):
                try:
                    subprocess.Popen(
                        [exe, f"--app={url}"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
                except OSError:
                    pass
    elif sys.platform.startswith("linux"):
        for binary in ("google-chrome", "chromium", "chromium-browser", "brave-browser", "microsoft-edge"):
            found = shutil.which(binary)
            if found:
                try:
                    subprocess.Popen(
                        [found, f"--app={url}"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    return
                except OSError:
                    pass

    try:
        webbrowser.open(url, new=1)
    except Exception:
        pass


def print_status(config: AppConfig) -> int:
    backend = create_platform_backend(config)
    try:
        ifaces = backend.list_interfaces()
        diag = backend.get_diagnostics(ifaces)
        print(f"DoubleWiFi v{__version__} ({diag.os_name} {diag.os_release}) | Admin={diag.is_admin}")
        print(f"Active WANs: {diag.active_wan_count} | Wi-Fi Adapters: {diag.wifi_adapter_count}")
        print("-" * 76)
        for iface in ifaces:
            state = "UP" if iface.is_routable else "DOWN"
            ssid_txt = f" SSID='{iface.ssid}'" if iface.ssid else ""
            print(
                f"  {iface.id:<18} [{iface.iface_type:<10}] {state:<4} "
                f"IP={iface.ipv4 or '-':<15} GW={iface.gateway or '-':<15} "
                f"role={iface.role} w={iface.weight}{ssid_txt}"
            )
        if diag.notes:
            print("\nNotes:")
            for n in diag.notes:
                print(f"  - {n}")
        return 0
    finally:
        backend.close()


async def _run_app(args: argparse.Namespace, config: AppConfig) -> int:
    app = DoubleWiFiApp(config=config)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except (NotImplementedError, RuntimeError):
                pass

    await app.start()

    if args.apply_routing:
        ifaces = app.iface_mgr.get_interfaces()
        ok, msg = app.backend.apply_multi_wan_routing(ifaces, enable_ecmp=args.ecmp)
        print(f"[Routing] {msg}")

    url = f"http://{config.web_host}:{app.web_server.port}"
    print("=" * 64)
    print(f"  DoubleWiFi v{__version__} is running!")
    print(f"  Control Center UI : {url}")
    print(f"  SOCKS5 Proxy      : {config.bind_host}:{config.socks_port}")
    print(f"  HTTP/HTTPS Proxy  : {config.bind_host}:{config.http_port}")
    print("  Press Ctrl+C to stop and restore system settings.")
    print("=" * 64)

    if not args.no_browser:
        open_dashboard_window(url)

    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        print("\nShutting down DoubleWiFi...")
        await app.stop()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="doublewifi",
        description="DoubleWiFi — Combine 2-3 Wi-Fi, Ethernet, and USB tethering connections on Linux & Windows.",
    )
    parser.add_argument("--version", action="version", version=f"doublewifi {__version__}")
    parser.add_argument("--web-port", type=int, help="Dashboard web UI port (default: 8787)")
    parser.add_argument("--socks-port", type=int, help="SOCKS5 proxy port (default: 1080)")
    parser.add_argument("--http-port", type=int, help="HTTP/HTTPS proxy port (default: 8080)")
    parser.add_argument(
        "--bind-host",
        help="Bind host for proxy & UI (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--strategy",
        choices=[
            "weighted_round_robin",
            "adaptive_speed",
            "least_connections",
            "lowest_latency",
            "failover_only",
        ],
        help="Default load balancing strategy",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the Control Center UI window",
    )
    parser.add_argument(
        "--apply-routing",
        action="store_true",
        help="Apply OS Multi-WAN routing tweaks at startup",
    )
    parser.add_argument(
        "--ecmp",
        action="store_true",
        help="With --apply-routing on Linux, also enable kernel ECMP multipath",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Print detected network adapters and exit",
    )
    parser.add_argument(
        "--restore",
        action="store_true",
        help="Restore OS routing / system proxy settings and exit",
    )
    return parser


def _is_already_running(host: str, port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=0.8) as resp:
            return resp.status == 200
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = AppConfig.load()

    if args.web_port:
        config.web_port = args.web_port
    if args.socks_port:
        config.socks_port = args.socks_port
    if args.http_port:
        config.http_port = args.http_port
    if args.bind_host:
        config.bind_host = args.bind_host
        config.web_host = args.bind_host
    if args.strategy:
        config.strategy = args.strategy

    if args.status:
        return print_status(config)

    if args.restore:
        backend = create_platform_backend(config)
        try:
            ok, msg = backend.restore_routing()
            print(msg)
            return 0 if ok else 1
        finally:
            backend.close()

    if _is_already_running(config.web_host, config.web_port):
        url = f"http://{config.web_host}:{config.web_port}"
        print(f"DoubleWiFi is already running at {url}")
        if not args.no_browser:
            open_dashboard_window(url)
        return 0

    try:
        return asyncio.run(_run_app(args, config))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
