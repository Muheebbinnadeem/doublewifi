"""Cross-platform persistent configuration for DoubleWiFi."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .models import BalanceStrategy, InterfaceRole


def get_config_dir() -> Path:
    """Return the OS-appropriate directory for DoubleWiFi configuration."""
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "DoubleWiFi"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base_dir = Path(xdg) if xdg else Path.home() / ".config"
    return base_dir / "doublewifi"


def get_default_download_dir() -> str:
    """Return the user's Downloads folder if it exists, otherwise home directory."""
    downloads = Path.home() / "Downloads"
    if downloads.exists() and downloads.is_dir():
        return str(downloads)
    return str(Path.home())


@dataclass
class InterfacePreference:
    role: InterfaceRole = "active"
    weight: int = 5


@dataclass
class AppConfig:
    web_host: str = "127.0.0.1"
    web_port: int = 8787
    bind_host: str = "127.0.0.1"
    socks_port: int = 1080
    http_port: int = 8080
    strategy: BalanceStrategy = "weighted_round_robin"
    proxy_enabled: bool = True
    auto_failover: bool = True
    health_probe_host: str = "1.1.1.1"
    health_probe_port: int = 443
    health_interval_sec: float = 4.0
    connect_timeout_sec: float = 4.5
    download_dir: str = field(default_factory=get_default_download_dir)
    interfaces: dict[str, dict[str, Any]] = field(default_factory=dict)
    system_state_backup: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def config_path(cls) -> Path:
        return get_config_dir() / "config.json"

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        target = path or cls.config_path()
        if not target.exists():
            cfg = cls()
            cfg.save(target)
            return cfg
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        defaults = asdict(cls())
        merged = {**defaults, **{k: v for k, v in raw.items() if k in defaults}}
        return cls(**merged)

    def save(self, path: Path | None = None) -> None:
        target = path or self.config_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    def get_interface_pref(self, iface_id: str) -> InterfacePreference:
        raw = self.interfaces.get(iface_id, {})
        role = raw.get("role", "active")
        if role not in ("active", "backup", "disabled"):
            role = "active"
        try:
            weight = int(raw.get("weight", 5))
        except (TypeError, ValueError):
            weight = 5
        weight = max(1, min(10, weight))
        return InterfacePreference(role=role, weight=weight)

    def set_interface_pref(
        self,
        iface_id: str,
        role: InterfaceRole | None = None,
        weight: int | None = None,
    ) -> InterfacePreference:
        cur = self.get_interface_pref(iface_id)
        new_role = role if role in ("active", "backup", "disabled") else cur.role
        new_weight = max(1, min(10, int(weight))) if weight is not None else cur.weight
        self.interfaces[iface_id] = {"role": new_role, "weight": new_weight}
        return InterfacePreference(role=new_role, weight=new_weight)
