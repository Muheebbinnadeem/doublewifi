"""Data models for DoubleWiFi."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

InterfaceType = Literal["wifi", "ethernet", "usb_tether", "other"]
InterfaceRole = Literal["active", "backup", "disabled"]
BalanceStrategy = Literal[
    "weighted_round_robin",
    "least_connections",
    "lowest_latency",
    "adaptive_speed",
    "failover_only",
]


@dataclass
class NetworkInterface:
    """Represents a physical or tethering network adapter and its live metrics."""

    id: str
    display_name: str
    ifindex: int = 0
    iface_type: InterfaceType = "other"
    is_up: bool = False
    has_internet: bool = False
    ipv4: str | None = None
    prefix_len: int | None = None
    gateway: str | None = None
    mac: str | None = None
    ssid: str | None = None
    signal_percent: int | None = None
    metric: int | None = None
    policy_routed: bool = False
    role: InterfaceRole = "active"
    weight: int = 5
    latency_ms: float | None = None
    jitter_ms: float | None = None
    rx_bytes_total: int = 0
    tx_bytes_total: int = 0
    rx_bps: float = 0.0
    tx_bps: float = 0.0
    proxy_rx_bps: float = 0.0
    proxy_tx_bps: float = 0.0
    proxy_rx_total: int = 0
    proxy_tx_total: int = 0
    active_connections: int = 0
    total_connections: int = 0
    failed_connections: int = 0
    cooldown_until: float = 0.0
    driver_note: str | None = None

    @property
    def is_routable(self) -> bool:
        """True if the interface is up, has an IPv4 address, and can send traffic."""
        return bool(self.is_up and self.ipv4)

    @property
    def is_eligible(self) -> bool:
        """True if the interface can currently be chosen for traffic."""
        return self.is_routable and self.role != "disabled"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["is_routable"] = self.is_routable
        data["is_eligible"] = self.is_eligible
        return data


@dataclass
class WifiNetwork:
    """Represents a nearby Wi-Fi network returned from an adapter scan."""

    ssid: str
    bssid: str = ""
    signal_percent: int = 0
    security: str = ""
    channel: str = ""
    band: str = ""
    in_use: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PlatformDiagnostics:
    """Platform-specific diagnostics and capability checks."""

    os_name: str
    os_release: str
    is_admin: bool
    wifi_adapter_count: int
    active_wan_count: int
    single_card_multi_sta_supported: bool
    policy_routing_ready: bool
    ecmp_multipath_active: bool
    system_proxy_enabled: bool
    system_proxy_address: str | None = None
    windows_minimize_connections_blocking: bool | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProxyConnectionEvent:
    """Recent proxy connection record for live visibility."""

    timestamp: float
    protocol: str
    target: str
    interface_id: str
    status: str
    latency_ms: float | None = None
    bytes_rx: int = 0
    bytes_tx: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DownloadSegment:
    """Tracks one byte-range chunk of a turbo download."""

    index: int
    start: int
    end: int
    downloaded: int = 0
    interface_id: str = ""
    speed_bps: float = 0.0
    status: str = "pending"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DownloadTask:
    """Represents a multi-interface accelerated download job."""

    id: str
    url: str
    filename: str
    save_path: str
    total_bytes: int = 0
    downloaded_bytes: int = 0
    status: str = "queued"
    speed_bps: float = 0.0
    supports_range: bool = False
    threads: int = 8
    per_interface_bytes: dict[str, int] = field(default_factory=dict)
    segments: list[DownloadSegment] = field(default_factory=list)
    error: str | None = None
    created_at: float = 0.0
    completed_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "filename": self.filename,
            "save_path": self.save_path,
            "total_bytes": self.total_bytes,
            "downloaded_bytes": self.downloaded_bytes,
            "status": self.status,
            "speed_bps": self.speed_bps,
            "supports_range": self.supports_range,
            "threads": self.threads,
            "per_interface_bytes": dict(self.per_interface_bytes),
            "segments": [s.to_dict() for s in self.segments],
            "error": self.error,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
        }
