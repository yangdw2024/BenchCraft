from __future__ import annotations

import heapq
from dataclasses import dataclass
from typing import Any

NS_PER_SEC: int = 1_000_000_000


def _is_exact_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class TenantConfig:
    tenant_id: str
    parent_id: str | None
    rate_per_sec: int
    burst: int
    max_borrow: int = 0
    priority_floor: int = 0


class _TenantNode:
    __slots__ = (
        "config",
        "tat_scaled",
        "allowed",
        "denied",
        "shed",
        "borrowed_total",
        "active_reservations",
    )

    def __init__(self, config: TenantConfig) -> None:
        self.config: TenantConfig = config
        self.tat_scaled: int = 0
        self.allowed: int = 0
        self.denied: int = 0
        self.shed: int = 0
        self.borrowed_total: int = 0
        self.active_reservations: int = 0


class _Reservation:
    __slots__ = (
        "reservation_id",
        "tenant_id",
        "cost",
        "expires_at_ns",
        "debt_0_at_reserve",
        "status",
    )

    def __init__(
        self,
        reservation_id: str,
        tenant_id: str,
        cost: int,
        expires_at_ns: int,
        debt_0_at_reserve: int,
    ) -> None:
        self.reservation_id: str = reservation_id
        self.tenant_id: str = tenant_id
        self.cost: int = cost
        self.expires_at_ns: int = expires_at_ns
        self.debt_0_at_reserve: int = debt_0_at_reserve
        self.status: str = "ACTIVE"


class QuotaMesh:
    """Hierarchical Multi-Tenant Exact-Integer GCRA & Atomic Reservation Quota Mesh."""

    def __init__(self, tenants: list[TenantConfig]) -> None:
        if not isinstance(tenants, list):
            raise ValueError("tenants must be a list of TenantConfig")

        self._nodes: dict[str, _TenantNode] = {}
        for cfg in tenants:
            if not isinstance(cfg, TenantConfig):
                raise ValueError("Each tenant must be a TenantConfig instance")
            if not isinstance(cfg.tenant_id, str) or not cfg.tenant_id:
                raise ValueError("tenant_id must be a non-empty string")
            if cfg.tenant_id in self._nodes:
                raise ValueError(f"Duplicate tenant_id: {cfg.tenant_id!r}")
            if cfg.parent_id is not None and not isinstance(cfg.parent_id, str):
                raise ValueError("parent_id must be a string or None")
            if not _is_exact_int(cfg.rate_per_sec) or cfg.rate_per_sec <= 0:
                raise ValueError("rate_per_sec must be a positive integer")
            if not _is_exact_int(cfg.burst) or cfg.burst <= 0:
                raise ValueError("burst must be a positive integer")
            if not _is_exact_int(cfg.max_borrow) or cfg.max_borrow < 0:
                raise ValueError("max_borrow must be a non-negative integer")
            if not _is_exact_int(cfg.priority_floor) or cfg.priority_floor < 0:
                raise ValueError("priority_floor must be a non-negative integer")
            self._nodes[cfg.tenant_id] = _TenantNode(cfg)

        # Validate parent references and detect cycles; precompute ancestor chains.
        self._chains: dict[str, list[_TenantNode]] = {}
        for tid in self._nodes:
            chain: list[_TenantNode] = []
            visited: set[str] = set()
            curr_id: str | None = tid
            while curr_id is not None:
                if curr_id in visited:
                    raise ValueError(f"Cycle detected in tenant hierarchy involving {curr_id!r}")
                node = self._nodes.get(curr_id)
                if node is None:
                    raise ValueError(f"Unknown parent_id: {curr_id!r}")
                visited.add(curr_id)
                chain.append(node)
                curr_id = node.config.parent_id
            self._chains[tid] = chain

        self._reservations: dict[str, _Reservation] = {}
        self._expiry_heap: list[tuple[int, int, str]] = []
        self._next_res_seq: int = 0

    def _validate_now(self, now_ns: int) -> None:
        if not _is_exact_int(now_ns) or now_ns < 0:
            raise ValueError("now_ns must be a non-negative integer")

    def _validate_request_args(
        self,
        tenant_id: str,
        cost: int,
        now_ns: int,
        priority: int,
    ) -> list[_TenantNode]:
        if not isinstance(tenant_id, str) or tenant_id not in self._chains:
            raise ValueError(f"Unknown tenant_id: {tenant_id!r}")
        if not _is_exact_int(cost) or cost <= 0:
            raise ValueError("cost must be a positive integer")
        self._validate_now(now_ns)
        if not _is_exact_int(priority) or priority < 0:
            raise ValueError("priority must be a non-negative integer")
        return self._chains[tenant_id]

    def _expire_reservations(self, now_ns: int) -> None:
        while self._expiry_heap and self._expiry_heap[0][0] <= now_ns:
            expires_at_ns, _seq, res_id = heapq.heappop(self._expiry_heap)
            res = self._reservations.get(res_id)
            if res is None or res.status != "ACTIVE":
                continue
            res.status = "EXPIRED"
            self._nodes[res.tenant_id].active_reservations -= 1
            refund_scaled = res.cost * NS_PER_SEC
            for node in self._chains[res.tenant_id]:
                floor_tat = expires_at_ns * node.config.rate_per_sec
                node.tat_scaled = max(floor_tat, node.tat_scaled - refund_scaled)

    @staticmethod
    def _compute_borrowed(debt_0: int, burst_0: int, cost: int) -> int:
        burst_scaled = burst_0 * NS_PER_SEC
        new_debt = debt_0 + cost * NS_PER_SEC
        if new_debt <= burst_scaled:
            return 0
        prev_over = max(0, debt_0 - burst_scaled)
        new_over = new_debt - burst_scaled
        return (new_over - prev_over + NS_PER_SEC - 1) // NS_PER_SEC

    def _evaluate_chain(
        self,
        chain: list[_TenantNode],
        cost: int,
        now_ns: int,
        priority: int,
    ) -> tuple[bool, int, int, str, int]:
        """Evaluate GCRA, congestion shedding, and borrowing atomically without mutating state.

        Returns (allowed, borrowed, retry_after_ns, reason, debt_0).
        """
        cost_scaled = cost * NS_PER_SEC
        node_0 = chain[0]
        can_borrow = (
            len(chain) > 1
            and node_0.config.max_borrow > 0
            and priority >= chain[1].config.priority_floor
        )
        max_cap_0 = node_0.config.burst + node_0.config.max_borrow if can_borrow else node_0.config.burst

        shed_triggered = False
        exceeds_burst = False
        rate_limited = False
        max_retry_ns = 0
        debt_0 = 0

        for idx, node in enumerate(chain):
            cfg = node.config
            rate = cfg.rate_per_sec
            burst = cfg.burst
            burst_scaled = burst * NS_PER_SEC
            scaled_now = now_ns * rate
            debt = max(0, node.tat_scaled - scaled_now)
            if idx == 0:
                debt_0 = debt

            avail_scaled = max(0, burst_scaled - debt)

            # 1. Priority shedding check (congestion mode: avail < 20% of burst)
            if priority < cfg.priority_floor and avail_scaled * 5 < burst_scaled:
                shed_triggered = True
                max_debt_no_congestion = (4 * burst_scaled) // 5
                excess_cong = debt - max_debt_no_congestion
                if excess_cong > 0:
                    dt_cong = (excess_cong + rate - 1) // rate
                    if dt_cong > max_retry_ns:
                        max_retry_ns = dt_cong

            # 2. Capacity check
            max_cap = max_cap_0 if idx == 0 else burst
            if cost > max_cap:
                exceeds_burst = True
            else:
                max_debt_for_cost = (max_cap - cost) * NS_PER_SEC
                if debt > max_debt_for_cost:
                    rate_limited = True
                    excess_cap = debt - max_debt_for_cost
                    dt_cap = (excess_cap + rate - 1) // rate
                    if dt_cap > max_retry_ns:
                        max_retry_ns = dt_cap

        if shed_triggered:
            retry_ns = -1 if exceeds_burst else max_retry_ns
            return False, 0, retry_ns, "PRIORITY_SHED", debt_0

        if exceeds_burst:
            return False, 0, -1, "EXCEEDS_BURST", debt_0

        if rate_limited:
            return False, 0, max_retry_ns, "RATE_LIMITED", debt_0

        borrowed = self._compute_borrowed(debt_0, node_0.config.burst, cost)
        return True, borrowed, 0, "OK", debt_0

    def _consume_chain(self, chain: list[_TenantNode], cost: int, now_ns: int) -> None:
        cost_scaled = cost * NS_PER_SEC
        for node in chain:
            scaled_now = now_ns * node.config.rate_per_sec
            node.tat_scaled = max(node.tat_scaled, scaled_now) + cost_scaled

    def check_and_consume(
        self,
        tenant_id: str,
        cost: int,
        now_ns: int,
        priority: int = 1,
    ) -> dict[str, Any]:
        chain = self._validate_request_args(tenant_id, cost, now_ns, priority)
        self._expire_reservations(now_ns)

        allowed, borrowed, retry_after_ns, reason, _debt_0 = self._evaluate_chain(
            chain, cost, now_ns, priority
        )
        node_0 = chain[0]
        if allowed:
            self._consume_chain(chain, cost, now_ns)
            node_0.allowed += 1
            node_0.borrowed_total += borrowed
            return {
                "allowed": True,
                "borrowed": borrowed,
                "retry_after_ns": 0,
                "reason": "OK",
            }

        node_0.denied += 1
        if reason == "PRIORITY_SHED":
            node_0.shed += 1
        return {
            "allowed": False,
            "borrowed": 0,
            "retry_after_ns": retry_after_ns,
            "reason": reason,
        }

    def reserve(
        self,
        tenant_id: str,
        cost: int,
        now_ns: int,
        ttl_ns: int,
        priority: int = 1,
    ) -> str | None:
        chain = self._validate_request_args(tenant_id, cost, now_ns, priority)
        if not _is_exact_int(ttl_ns) or ttl_ns <= 0:
            raise ValueError("ttl_ns must be a positive integer")
        self._expire_reservations(now_ns)

        allowed, _borrowed, _retry_after_ns, reason, debt_0 = self._evaluate_chain(
            chain, cost, now_ns, priority
        )
        node_0 = chain[0]
        if not allowed:
            node_0.denied += 1
            if reason == "PRIORITY_SHED":
                node_0.shed += 1
            return None

        self._consume_chain(chain, cost, now_ns)
        self._next_res_seq += 1
        seq = self._next_res_seq
        res_id = f"res_{seq}"
        expires_at_ns = now_ns + ttl_ns
        res = _Reservation(
            reservation_id=res_id,
            tenant_id=tenant_id,
            cost=cost,
            expires_at_ns=expires_at_ns,
            debt_0_at_reserve=debt_0,
        )
        self._reservations[res_id] = res
        node_0.active_reservations += 1
        heapq.heappush(self._expiry_heap, (expires_at_ns, seq, res_id))
        return res_id

    def commit(self, reservation_id: str, actual_cost: int, now_ns: int) -> bool:
        self._validate_now(now_ns)
        if not _is_exact_int(actual_cost):
            raise ValueError("actual_cost must be an integer")
        self._expire_reservations(now_ns)

        res = self._reservations.get(reservation_id)
        if res is None or res.status != "ACTIVE":
            return False
        if actual_cost < 0 or actual_cost > res.cost:
            return False

        res.status = "COMMITTED"
        chain = self._chains[res.tenant_id]
        node_0 = chain[0]
        node_0.active_reservations -= 1
        node_0.allowed += 1
        final_borrowed = self._compute_borrowed(
            res.debt_0_at_reserve, node_0.config.burst, actual_cost
        )
        node_0.borrowed_total += final_borrowed

        refund = res.cost - actual_cost
        if refund > 0:
            refund_scaled = refund * NS_PER_SEC
            for node in chain:
                floor_tat = now_ns * node.config.rate_per_sec
                node.tat_scaled = max(floor_tat, node.tat_scaled - refund_scaled)
        return True

    def release(self, reservation_id: str, now_ns: int) -> bool:
        self._validate_now(now_ns)
        self._expire_reservations(now_ns)

        res = self._reservations.get(reservation_id)
        if res is None or res.status != "ACTIVE":
            return False

        res.status = "RELEASED"
        chain = self._chains[res.tenant_id]
        chain[0].active_reservations -= 1
        refund_scaled = res.cost * NS_PER_SEC
        for node in chain:
            floor_tat = now_ns * node.config.rate_per_sec
            node.tat_scaled = max(floor_tat, node.tat_scaled - refund_scaled)
        return True

    def snapshot_metrics(self, now_ns: int) -> dict[str, dict[str, int]]:
        self._validate_now(now_ns)
        self._expire_reservations(now_ns)

        snapshot: dict[str, dict[str, int]] = {}
        for tid, node in self._nodes.items():
            cfg = node.config
            scaled_now = now_ns * cfg.rate_per_sec
            debt_scaled = max(0, node.tat_scaled - scaled_now)
            avail_scaled = max(0, cfg.burst * NS_PER_SEC - debt_scaled)
            available_tokens = avail_scaled // NS_PER_SEC
            snapshot[tid] = {
                "allowed": node.allowed,
                "denied": node.denied,
                "shed": node.shed,
                "borrowed_total": node.borrowed_total,
                "active_reservations": node.active_reservations,
                "available_tokens": available_tokens,
            }
        return snapshot
