"""Abstract base class for OS-specific network management."""

from __future__ import annotations

import socket
from abc import ABC, abstractmethod

from ..config import AppConfig
from ..models import NetworkInterface, PlatformDiagnostics, WifiNetwork


class PlatformBackend(ABC):
    """Defines cross-platform interface discovery, Wi-Fi, routing, and socket binding."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    @abstractmethod
    def is_admin(self) -> bool:
        """Return True if running with elevated/root privileges."""

    @abstractmethod
    def list_interfaces(self) -> list[NetworkInterface]:
        """Discover physical/USB network interfaces and their current IP/gateway/Wi-Fi info."""

    @abstractmethod
    def get_io_counters(self) -> dict[str, tuple[int, int]]:
        """Return {iface_id: (rx_bytes, tx_bytes)} for live bandwidth graphing."""

    @abstractmethod
    def scan_wifi(self, iface_id: str) -> list[WifiNetwork]:
        """Scan nearby Wi-Fi SSIDs using a specific wireless interface."""

    @abstractmethod
    def connect_wifi(
        self, iface_id: str, ssid: str, password: str | None = None
    ) -> tuple[bool, str]:
        """Connect a specific wireless interface to an SSID."""

    @abstractmethod
    def disconnect_wifi(self, iface_id: str) -> tuple[bool, str]:
        """Disconnect a specific wireless interface."""

    @abstractmethod
    def bind_socket_to_interface(
        self, sock: socket.socket, iface: NetworkInterface
    ) -> None:
        """Force an outbound socket onto the specified interface."""

    @abstractmethod
    def get_diagnostics(
        self, interfaces: list[NetworkInterface]
    ) -> PlatformDiagnostics:
        """Return OS-level diagnostic flags and actionable notes."""

    @abstractmethod
    def apply_multi_wan_routing(
        self, interfaces: list[NetworkInterface], enable_ecmp: bool = False
    ) -> tuple[bool, str]:
        """Configure OS routing rules (policy routing / ECMP / metrics)."""

    @abstractmethod
    def restore_routing(self) -> tuple[bool, str]:
        """Undo any OS routing modifications made by DoubleWiFi."""

    @abstractmethod
    def set_interface_metric(self, iface_id: str, metric: int) -> tuple[bool, str]:
        """Set route metric for a specific interface."""

    @abstractmethod
    def get_system_proxy_status(self) -> tuple[bool, str | None]:
        """Return (enabled, proxy_address) for OS desktop proxy settings."""

    @abstractmethod
    def set_system_proxy(
        self,
        enable: bool,
        socks_host: str = "127.0.0.1",
        socks_port: int = 1080,
        http_port: int = 8080,
    ) -> tuple[bool, str]:
        """Enable or restore OS-level desktop proxy settings."""

    @abstractmethod
    def launch_browser_with_proxy(
        self, socks_port: int, http_port: int, url: str = ""
    ) -> tuple[bool, str]:
        """Launch a browser configured to route all traffic through DoubleWiFi."""

    @abstractmethod
    def fix_simultaneous_connections(self) -> tuple[bool, str]:
        """Apply OS tweaks so Wi-Fi + Ethernet/2nd Wi-Fi remain connected together."""

    def close(self) -> None:
        """Clean up any persistent helper processes."""
        return None
