"""Tests for Multi-WAN LoadBalancer strategies and failover."""

from __future__ import annotations

import time
import unittest

from doublewifi.engine.balancer import LoadBalancer
from doublewifi.models import NetworkInterface


def make_iface(
    iface_id: str,
    *,
    role: str = "active",
    weight: int = 5,
    is_up: bool = True,
    has_internet: bool = True,
    ipv4: str = "192.168.1.10",
    latency_ms: float | None = 20.0,
    active_conns: int = 0,
    rx_bps: float = 0.0,
) -> NetworkInterface:
    return NetworkInterface(
        id=iface_id,
        display_name=iface_id,
        is_up=is_up,
        has_internet=has_internet,
        ipv4=ipv4 if is_up else None,
        role=role,  # type: ignore[arg-type]
        weight=weight,
        latency_ms=latency_ms,
        active_connections=active_conns,
        rx_bytes_total=0,
        tx_bytes_total=0,
        rx_bps=rx_bps,
    )


class TestLoadBalancer(unittest.TestCase):
    def test_smooth_weighted_round_robin_proportions(self) -> None:
        lb = LoadBalancer()
        a = make_iface("wlan0", weight=6)
        b = make_iface("eth0", weight=2)

        counts = {"wlan0": 0, "eth0": 0}
        first_eight = []
        for _ in range(80):
            chosen = lb.pick_candidates([a, b], strategy="weighted_round_robin")[0]
            counts[chosen.id] += 1
            if len(first_eight) < 8:
                first_eight.append(chosen.id)

        self.assertEqual(counts["wlan0"], 60)
        self.assertEqual(counts["eth0"], 20)
        # Smooth interleaving should not put 6 wlan0 in a row before eth0
        self.assertIn("eth0", first_eight[:4])

    def test_least_connections_respects_weight(self) -> None:
        lb = LoadBalancer()
        a = make_iface("wlan0", weight=6, active_conns=6)  # ratio 1.0
        b = make_iface("wlan1", weight=4, active_conns=1)  # ratio 0.25
        chosen = lb.pick_candidates([a, b], strategy="least_connections")[0]
        self.assertEqual(chosen.id, "wlan1")

    def test_lowest_latency_picks_fastest_ping(self) -> None:
        lb = LoadBalancer()
        a = make_iface("wlan0", latency_ms=85.0)
        b = make_iface("eth0", latency_ms=11.5)
        chosen = lb.pick_candidates([a, b], strategy="lowest_latency")[0]
        self.assertEqual(chosen.id, "eth0")

    def test_backup_used_only_when_active_unavailable(self) -> None:
        lb = LoadBalancer()
        active = make_iface("wlan0", role="active", is_up=True, has_internet=True)
        backup = make_iface("usb0", role="backup", is_up=True, has_internet=True)
        disabled = make_iface("wlan1", role="disabled", is_up=True, has_internet=True)

        cands = lb.pick_candidates([active, backup, disabled], strategy="weighted_round_robin")
        self.assertEqual([c.id for c in cands], ["wlan0", "usb0"])

        # Now active goes down -> backup takes primary spot
        active_down = make_iface("wlan0", role="active", is_up=False, has_internet=False)
        cands2 = lb.pick_candidates([active_down, backup, disabled])
        self.assertEqual([c.id for c in cands2], ["usb0"])

    def test_cooldown_demotes_failing_interface(self) -> None:
        lb = LoadBalancer()
        a = make_iface("wlan0", weight=8)
        a.cooldown_until = time.monotonic() + 10.0
        b = make_iface("eth0", weight=2)

        chosen = lb.pick_candidates([a, b], strategy="weighted_round_robin")[0]
        self.assertEqual(chosen.id, "eth0")


if __name__ == "__main__":
    unittest.main()
