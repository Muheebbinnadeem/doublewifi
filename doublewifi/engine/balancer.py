"""Multi-WAN load balancing & failover selection algorithms."""

from __future__ import annotations

import threading
import time

from ..models import BalanceStrategy, NetworkInterface


class LoadBalancer:
    """Thread-safe interface selector supporting weighted RR, least-conn, latency, adaptive, and failover."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current_weights: dict[str, int] = {}

    def _smooth_wrr_order(
        self, candidates: list[NetworkInterface]
    ) -> list[NetworkInterface]:
        """Nginx-style smooth weighted round-robin selection, returning ordered preference list."""
        if len(candidates) <= 1:
            return list(candidates)

        with self._lock:
            total_weight = 0
            best: NetworkInterface | None = None
            best_score = -10**9

            present_ids = {c.id for c in candidates}
            for dead_id in list(self._current_weights):
                if dead_id not in present_ids:
                    del self._current_weights[dead_id]

            for iface in candidates:
                w = max(1, min(10, int(iface.weight)))
                total_weight += w
                cur = self._current_weights.get(iface.id, 0) + w
                self._current_weights[iface.id] = cur
                if cur > best_score:
                    best_score = cur
                    best = iface

            assert best is not None
            self._current_weights[best.id] -= total_weight

        others = [c for c in candidates if c.id != best.id]
        others.sort(key=lambda c: (-c.weight, c.active_connections, c.latency_ms or 9999.0))
        return [best, *others]

    def pick_candidates(
        self,
        interfaces: list[NetworkInterface],
        strategy: BalanceStrategy = "weighted_round_robin",
        auto_failover: bool = True,
    ) -> list[NetworkInterface]:
        """Return ordered candidate interfaces for an outbound connection."""
        now = time.monotonic()

        active_pool = [
            i
            for i in interfaces
            if i.is_routable and i.role == "active" and i.cooldown_until <= now
        ]
        if not active_pool:
            active_pool = [i for i in interfaces if i.is_routable and i.role == "active"]

        backup_pool = [
            i
            for i in interfaces
            if i.is_routable and i.role == "backup" and i.cooldown_until <= now
        ]
        if not backup_pool:
            backup_pool = [i for i in interfaces if i.is_routable and i.role == "backup"]

        healthy_active = [i for i in active_pool if i.has_internet and i.cooldown_until <= now]
        if healthy_active:
            primary_pool = healthy_active
            fallback_pool = [i for i in active_pool if i not in healthy_active] + backup_pool
        elif active_pool:
            primary_pool = active_pool
            fallback_pool = backup_pool
        else:
            primary_pool = backup_pool
            fallback_pool = []

        if not primary_pool:
            return []

        if strategy == "weighted_round_robin":
            ordered = self._smooth_wrr_order(primary_pool)
        elif strategy == "least_connections":
            ordered = sorted(
                primary_pool,
                key=lambda i: (
                    i.active_connections / max(1, i.weight),
                    i.latency_ms if i.latency_ms is not None else 500.0,
                    -i.weight,
                ),
            )
        elif strategy == "lowest_latency":
            ordered = sorted(
                primary_pool,
                key=lambda i: (
                    (i.latency_ms if i.latency_ms is not None else 500.0)
                    + (i.active_connections * 4.0) / max(1, i.weight),
                    -i.weight,
                ),
            )
        elif strategy == "adaptive_speed":
            def score(i: NetworkInterface) -> float:
                mbps = (i.rx_bps + i.tx_bps) * 8.0 / 1_000_000.0
                lat = i.latency_ms if i.latency_ms is not None else 80.0
                return (i.weight * 10.0) + min(mbps, 200.0) - (lat * 0.15) - (i.active_connections * 3.0)

            ordered = sorted(primary_pool, key=score, reverse=True)
        elif strategy == "failover_only":
            ordered = sorted(
                primary_pool,
                key=lambda i: (
                    -i.weight,
                    i.latency_ms if i.latency_ms is not None else 500.0,
                ),
            )
        else:
            ordered = self._smooth_wrr_order(primary_pool)

        if not auto_failover:
            return ordered[:1]

        seen = {i.id for i in ordered}
        for fb in fallback_pool:
            if fb.id not in seen:
                ordered.append(fb)
                seen.add(fb.id)
        return ordered
