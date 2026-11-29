"""Platform backend factory."""

from __future__ import annotations

import sys

from ..config import AppConfig
from .base import PlatformBackend


def create_platform_backend(config: AppConfig) -> PlatformBackend:
    """Instantiate the appropriate backend for Linux or Windows."""
    if sys.platform.startswith("win"):
        from .windows import WindowsPlatformBackend

        return WindowsPlatformBackend(config)
    if sys.platform.startswith("linux"):
        from .linux import LinuxPlatformBackend

        return LinuxPlatformBackend(config)
    raise RuntimeError(
        f"Unsupported operating system '{sys.platform}'. DoubleWiFi supports Linux and Windows."
    )


__all__ = ["PlatformBackend", "create_platform_backend"]
