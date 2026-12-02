from __future__ import annotations

import heapq
from dataclasses import dataclass
from typing import Any

NS_PER_SEC: int = 1_000_000_000


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class TenantConfig:
    tenant_id: str
    parent_id: str | None
    rate_per_sec: int
    burst: int
    max_borrow: int = 0
    priority_floor: int = 0


@dataclass
class _TenantNode:
    config: TenantConfig
    tat_scaled: int = 0
    allowed: int = 0
    denied: int = 0
    shed: int = 0
    borrowed_total: int = 0
    active_reservations: int = 0


@dataclass
class _Reservation:
    reservation_id: str
    tenant_id: str
    chain: list[_TenantNode]
    reserved_cost: int
    borrowed: int
    expires_at_ns: int
    active: bool = True


class QuotaMesh:
    def __init__(self, tenants: list[TenantConfig]) -> None:
        self._nodes: dict[str, _TenantNode] = {}
        self._chains: dict[str, list[_TenantNode]] = {}
        self._reservations: dict[str, _Reservation] = {}
        self._expiry_heap: list[tuple[int, int, str]] = []
        self._next_res_seq: int = 0

        for cfg in tenants:
            if not isinstance(cfg.tenant_id, str) or not cfg.tenant_id:
                raise ValueError("tenant_id must be a non-empty string")
            if cfg.tenant_id in self._nodes:
                raise ValueError(f"Duplicate tenant_id: {cfg.tenant_id!r}")
            if cfg.parent_id is not None and (
                not isinstance(cfg.parent_id, str) or not cfg.parent_id
            ):
                raise ValueError("parent_id must be None or a non-empty string")
            if not _is_strict_int(cfg.rate_per_sec) or cfg.rate_per_sec <= 0:
                raise ValueError("rate_per_sec must be a positive integer")
            if not _is_strict_int(cfg.burst) or cfg.burst <= 0:
                raise ValueError("burst must be a positive integer")
            if not _is_strict_int(cfg.max_borrow) or cfg.max_borrow < 0:
                raise ValueError("max_borrow must be a non-negative integer")
            if not _is_strict_int(cfg.priority_floor) or cfg.priority_floor < 0:
                raise ValueError("priority_floor must be a non-negative integer")

            self._nodes[cfg.tenant_id] = _TenantNode(config=cfg)

        for tid, node in self._nodes.items():
            parent_id = node.config.parent_id
            if parent_id is not None and parent_id not in self._nodes:
                raise ValueError(
                    f"Unknown parent_id {parent_id!r} for tenant {tid!r}"
                )

        # Build chains and detect cycles
        for tid in self._nodes:
            chain: list[_TenantNode] = []
            visited: set[str] = set()
            curr_id: str | None = tid
            while curr_id is not None:
                if curr_id in visited:
                    raise ValueError(f"Cycle detected involving tenant {curr_id!r}")
                visited.add(curr_id)
                curr_node = self._nodes[curr_id]
                chain.append(curr_node)
                curr_id = curr_node.config.parent_id
            self._chains[tid] = chain

    def _validate_now(self, now_ns: int) -> None:
        if not _is_strict_int(now_ns) or now_ns < 0:
            raise ValueError("now_ns must be a non-negative integer")

    def _validate_tenant(self, tenant_id: str) -> list[_TenantNode]:
        if not isinstance(tenant_id, str) or tenant_id not in self._chains:
            raise ValueError(f"Unknown tenant_id: {tenant_id!r}")
        return self._chains[tenant_id]

    def _expire_up_to(self, now_ns: int) -> None:
        while self._expiry_heap and self._expiry_heap[0][0] <= now_ns:
            expires_at_ns, _, res_id = heapq.heappop(self._expiry_heap)
            res = self._reservations.get(res_id)
            if res is None or not res.active:
                continue
            res.active = False
            self._nodes[res.tenant_id].active_reservations -= 1
            refund_scaled = res.reserved_cost * NS_PER_SEC
            for node in res.chain:
                scaled_exp = expires_at_ns * node.config.rate_per_sec
                node.tat_scaled = max(scaled_exp, node.tat_scaled - refund_scaled)

    def _compute_retry_after(
        self,
        chain: list[_TenantNode],
        cost: int,
        now_ns: int,
        priority: int,
    ) -> tuple[int, bool]:
        """Return (retry_after_ns, exceeds_burst)."""
        max_dt = 0
        node_0 = chain[0]
        can_borrow = (
            len(chain) > 1
            and node_0.config.max_borrow > 0
            and priority >= chain[1].config.priority_floor
        )
        cap_0 = node_0.config.burst + (node_0.config.max_borrow if can_borrow else 0)
        if cost > cap_0:
            return -1, True

        for i, node in enumerate(chain):
            cfg = node.config
            cap = cap_0 if i == 0 else cfg.burst
            if cost > cap:
                return -1, True

            debt = max(0, node.tat_scaled - now_ns * cfg.rate_per_sec)

            # Congestion clearance wait if priority < priority_floor
            if priority < cfg.priority_floor:
                target_cong = (4 * cfg.burst * NS_PER_SEC) // 5
                if debt > target_cong:
                    needed = debt - target_cong
                    dt_cong = (needed + cfg.rate_per_sec - 1) // cfg.rate_per_sec
                    if dt_cong > max_dt:
                        max_dt = dt_cong

            # Capacity wait
            target_cap = (cap - cost) * NS_PER_SEC
            if debt > target_cap:
                needed = debt - target_cap
                dt_cap = (needed + cfg.rate_per_sec - 1) // cfg.rate_per_sec
                if dt_cap > max_dt:
                    max_dt = dt_cap

        return max_dt, False

    def _try_consume(
        self,
        chain: list[_TenantNode],
        cost: int,
        now_ns: int,
        priority: int,
    ) -> tuple[bool, int, int, str]:
        """Evaluate and atomically commit if allowed.

        Returns (allowed, borrowed, retry_after_ns, reason).
        """
        cost_scaled = cost * NS_PER_SEC

        # 1. Priority Shedding (Congestion Mode)
        for node in chain:
            cfg = node.config
            debt = max(0, node.tat_scaled - now_ns * cfg.rate_per_sec)
            avail_scaled = max(0, cfg.burst * NS_PER_SEC - debt)
            if avail_scaled * 5 < cfg.burst * NS_PER_SEC and priority < cfg.priority_floor:
                retry_after_ns, _ = self._compute_retry_after(
                    chain, cost, now_ns, priority
                )
                return False, 0, retry_after_ns, "PRIORITY_SHED"

        # 2. Capacity Check & Hierarchical Borrowing
        node_0 = chain[0]
        cfg_0 = node_0.config
        debt_0 = max(0, node_0.tat_scaled - now_ns * cfg_0.rate_per_sec)
        burst_0_scaled = cfg_0.burst * NS_PER_SEC

        if debt_0 + cost_scaled <= burst_0_scaled:
            borrowed = 0
        elif (
            len(chain) > 1
            and cfg_0.max_borrow > 0
            and priority >= chain[1].config.priority_floor
            and debt_0 + cost_scaled <= (cfg_0.burst + cfg_0.max_borrow) * NS_PER_SEC
        ):
            prev_over = max(0, debt_0 - burst_0_scaled)
            new_over = (debt_0 + cost_scaled) - burst_0_scaled
            borrowed = (new_over - prev_over + NS_PER_SEC - 1) // NS_PER_SEC
        else:
            retry_after_ns, exceeds = self._compute_retry_after(
                chain, cost, now_ns, priority
            )
            reason = "EXCEEDS_BURST" if exceeds else "RATE_LIMITED"
            return False, 0, retry_after_ns, reason

        for node in chain[1:]:
            cfg = node.config
            debt = max(0, node.tat_scaled - now_ns * cfg.rate_per_sec)
            if debt + cost_scaled > cfg.burst * NS_PER_SEC:
                retry_after_ns, exceeds = self._compute_retry_after(
                    chain, cost, now_ns, priority
                )
                reason = "EXCEEDS_BURST" if exceeds else "RATE_LIMITED"
                return False, 0, retry_after_ns, reason

        # 3. Atomic Commit
        for node in chain:
            scaled_now = now_ns * node.config.rate_per_sec
            node.tat_scaled = max(node.tat_scaled, scaled_now) + cost_scaled

        return True, borrowed, 0, "OK"

    def check_and_consume(
        self,
        tenant_id: str,
        cost: int,
        now_ns: int,
        priority: int = 1,
    ) -> dict[str, Any]:
        self._validate_now(now_ns)
        if not _is_strict_int(cost) or cost <= 0:
            raise ValueError("cost must be a positive integer")
        if not _is_strict_int(priority) or priority < 0:
            raise ValueError("priority must be a non-negative integer")
        chain = self._validate_tenant(tenant_id)

        self._expire_up_to(now_ns)

        allowed, borrowed, retry_after_ns, reason = self._try_consume(
            chain, cost, now_ns, priority
        )
        node_0 = chain[0]
        if allowed:
            node_0.allowed += 1
            node_0.borrowed_total += borrowed
        else:
            node_0.denied += 1
            if reason == "PRIORITY_SHED":
                node_0.shed += 1

        return {
            "allowed": allowed,
            "borrowed": borrowed,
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
        self._validate_now(now_ns)
        if not _is_strict_int(cost) or cost <= 0:
            raise ValueError("cost must be a positive integer")
        if not _is_strict_int(ttl_ns) or ttl_ns <= 0:
            raise ValueError("ttl_ns must be a positive integer")
        if not _is_strict_int(priority) or priority < 0:
            raise ValueError("priority must be a non-negative integer")
        chain = self._validate_tenant(tenant_id)

        self._expire_up_to(now_ns)

        allowed, borrowed, _, reason = self._try_consume(
            chain, cost, now_ns, priority
        )
        node_0 = chain[0]
        if not allowed:
            node_0.denied += 1
            if reason == "PRIORITY_SHED":
                node_0.shed += 1
            return None

        seq = self._next_res_seq
        self._next_res_seq += 1
        res_id = f"res_{seq}"
        expires_at_ns = now_ns + ttl_ns

        res = _Reservation(
            reservation_id=res_id,
            tenant_id=tenant_id,
            chain=chain,
            reserved_cost=cost,
            borrowed=borrowed,
            expires_at_ns=expires_at_ns,
        )
        self._reservations[res_id] = res
        node_0.active_reservations += 1
        heapq.heappush(self._expiry_heap, (expires_at_ns, seq, res_id))
        return res_id

    def commit(self, reservation_id: str, actual_cost: int, now_ns: int) -> bool:
        self._validate_now(now_ns)
        if not _is_strict_int(actual_cost):
            raise ValueError("actual_cost must be an integer")

        self._expire_up_to(now_ns)

        res = self._reservations.get(reservation_id)
        if res is None or not res.active:
            return False
        if actual_cost < 0 or actual_cost > res.reserved_cost:
            return False

        res.active = False
        node_0 = self._nodes[res.tenant_id]
        node_0.active_reservations -= 1
        node_0.allowed += 1

        refund = res.reserved_cost - actual_cost
        finalized_borrowed = max(0, res.borrowed - refund)
        node_0.borrowed_total += finalized_borrowed

        if refund > 0:
            refund_scaled = refund * NS_PER_SEC
            for node in res.chain:
                scaled_now = now_ns * node.config.rate_per_sec
                node.tat_scaled = max(scaled_now, node.tat_scaled - refund_scaled)

        return True

    def release(self, reservation_id: str, now_ns: int) -> bool:
        self._validate_now(now_ns)
        self._expire_up_to(now_ns)

        res = self._reservations.get(reservation_id)
        if res is None or not res.active:
            return False

        res.active = False
        self._nodes[res.tenant_id].active_reservations -= 1

        refund_scaled = res.reserved_cost * NS_PER_SEC
        for node in res.chain:
            scaled_now = now_ns * node.config.rate_per_sec
            node.tat_scaled = max(scaled_now, node.tat_scaled - refund_scaled)

        return True

    def snapshot_metrics(self, now_ns: int) -> dict[str, dict[str, int]]:
        self._validate_now(now_ns)
        self._expire_up_to(now_ns)

        result: dict[str, dict[str, int]] = {}
        for tid, node in self._nodes.items():
            cfg = node.config
            debt = max(0, node.tat_scaled - now_ns * cfg.rate_per_sec)
            avail_scaled = max(0, cfg.burst * NS_PER_SEC - debt)
            result[tid] = {
                "allowed": node.allowed,
                "denied": node.denied,
                "shed": node.shed,
                "borrowed_total": node.borrowed_total,
                "active_reservations": node.active_reservations,
                "available_tokens": avail_scaled // NS_PER_SEC,
            }
        return result
