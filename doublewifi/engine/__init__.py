"""Core Multi-WAN engines for DoubleWiFi."""

from .balancer import LoadBalancer
from .downloader import TurboDownloader
from .health import InterfaceManager
from .proxy import MultiWanProxyServer
from .speedtest import SpeedTester

__all__ = [
    "InterfaceManager",
    "LoadBalancer",
    "MultiWanProxyServer",
    "SpeedTester",
    "TurboDownloader",
]
