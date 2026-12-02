"""Hierarchical Multi-Tenant Exact-Integer GCRA & Atomic Reservation Quota Mesh.

Zero-dependency implementation using exact scaled-integer nanosecond arithmetic
(zero floating-point drift), atomic ancestor-chain evaluation/rollback, bounded
hierarchical borrowing, congestion-triggered priority shedding, and TTL-backed
multi-tenant reservations.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

NS_PER_SEC: int = 1_000_000_000


def _require_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an int, got {type(value).__name__}")
    return value


@dataclass(frozen=True)
class TenantConfig:
    """Static configuration for a single tenant node in the quota hierarchy."""

    tenant_id: str
    parent_id: str | None
    rate_per_sec: int
    burst: int
    max_borrow: int = 0
    priority_floor: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.tenant_id, str) or not self.tenant_id.strip():
            raise ValueError("tenant_id must be a non-empty string")
        if self.parent_id is not None and (
            not isinstance(self.parent_id, str) or not self.parent_id.strip()
        ):
            raise ValueError("parent_id must be None or a non-empty string")
        rate = _require_int(self.rate_per_sec, "rate_per_sec")
        burst = _require_int(self.burst, "burst")
        max_borrow = _require_int(self.max_borrow, "max_borrow")
        priority_floor = _require_int(self.priority_floor, "priority_floor")
        if rate <= 0:
            raise ValueError(f"rate_per_sec must be > 0, got {rate}")
        if burst <= 0:
            raise ValueError(f"burst must be > 0, got {burst}")
        if max_borrow < 0:
            raise ValueError(f"max_borrow must be >= 0, got {max_borrow}")
        if priority_floor < 0:
            raise ValueError(f"priority_floor must be >= 0, got {priority_floor}")


@dataclass
class _TenantNode:
    config: TenantConfig
    tat_scaled: int = 0
    allowed: int = 0
    denied: int = 0
    shed: int = 0
    borrowed_total: int = 0


@dataclass
class _Reservation:
    reservation_id: str
    seq: int
    tenant_id: str
    chain_ids: tuple[str, ...]
    reserved_cost: int
    borrowed: int
    created_at_ns: int
    expires_at_ns: int
    priority: int
    state: str = "ACTIVE"  # ACTIVE | COMMITTED | RELEASED | EXPIRED


class QuotaMesh:
    """Hierarchical multi-tenant exact-integer GCRA rate & quota reservation mesh."""

    def __init__(self, tenants: list[TenantConfig]) -> None:
        if not isinstance(tenants, list) or not tenants:
            raise ValueError("tenants must be a non-empty list of TenantConfig")

        self._nodes: dict[str, _TenantNode] = {}
        for cfg in tenants:
            if not isinstance(cfg, TenantConfig):
                raise ValueError(f"Expected TenantConfig, got {type(cfg).__name__}")
            if cfg.tenant_id in self._nodes:
                raise ValueError(f"Duplicate tenant_id: {cfg.tenant_id!r}")
            self._nodes[cfg.tenant_id] = _TenantNode(config=cfg)

        # Validate parent existence and acyclicity, precompute ancestor chains
        self._chains: dict[str, tuple[str, ...]] = {}
        for tid, node in self._nodes.items():
            parent_id = node.config.parent_id
            if parent_id is not None and parent_id not in self._nodes:
                raise ValueError(
                    f"Tenant {tid!r} references unknown parent_id {parent_id!r}"
                )

        for tid in self._nodes:
            chain: list[str] = []
            seen: set[str] = set()
            cur: str | None = tid
            while cur is not None:
                if cur in seen:
                    raise ValueError(f"Cycle detected in tenant hierarchy involving {cur!r}")
                seen.add(cur)
                chain.append(cur)
                cur = self._nodes[cur].config.parent_id
            self._chains[tid] = tuple(chain)

        self._reservations: dict[str, _Reservation] = {}
        self._next_res_seq: int = 1

    def _get_node(self, tenant_id: str) -> _TenantNode:
        if tenant_id not in self._nodes:
            raise ValueError(f"Unknown tenant_id: {tenant_id!r}")
        return self._nodes[tenant_id]

    @staticmethod
    def _debt_scaled(node: _TenantNode, now_ns: int) -> int:
        scaled_now = now_ns * node.config.rate_per_sec
        diff = node.tat_scaled - scaled_now
        return diff if diff > 0 else 0

    @staticmethod
    def _avail_scaled(node: _TenantNode, now_ns: int) -> int:
        debt = QuotaMesh._debt_scaled(node, now_ns)
        rem = node.config.burst * NS_PER_SEC - debt
        return rem if rem > 0 else 0

    @staticmethod
    def _is_congested(node: _TenantNode, now_ns: int) -> bool:
        avail = QuotaMesh._avail_scaled(node, now_ns)
        return avail * 5 < node.config.burst * NS_PER_SEC

    def _refund_chain(self, chain_ids: tuple[str, ...], refund_cost: int, at_ns: int) -> None:
        if refund_cost <= 0:
            return
        refund_scaled = refund_cost * NS_PER_SEC
        for tid in chain_ids:
            node = self._nodes[tid]
            floor_scaled = at_ns * node.config.rate_per_sec
            reduced = node.tat_scaled - refund_scaled
            node.tat_scaled = reduced if reduced > floor_scaled else floor_scaled

    def _expire_reservations(self, now_ns: int) -> None:
        expired = [
            res
            for res in self._reservations.values()
            if res.state == "ACTIVE" and res.expires_at_ns <= now_ns
        ]
        if not expired:
            return
        expired.sort(key=lambda r: (r.expires_at_ns, r.seq))
        for res in expired:
            self._refund_chain(res.chain_ids, res.reserved_cost, res.expires_at_ns)
            res.state = "EXPIRED"

    def _effective_limit_scaled(
        self,
        node: _TenantNode,
        is_leaf: bool,
        priority: int,
    ) -> int:
        cfg = node.config
        if is_leaf and cfg.parent_id is not None and cfg.max_borrow > 0:
            parent_cfg = self._nodes[cfg.parent_id].config
            if priority >= parent_cfg.priority_floor:
                return (cfg.burst + cfg.max_borrow) * NS_PER_SEC
        return cfg.burst * NS_PER_SEC

    def _compute_retry_after_ns(
        self,
        chain_ids: tuple[str, ...],
        cost: int,
        now_ns: int,
        priority: int,
    ) -> int:
        cost_scaled = cost * NS_PER_SEC
        max_wait = 0
        for idx, tid in enumerate(chain_ids):
            node = self._nodes[tid]
            cfg = node.config
            eff_limit = self._effective_limit_scaled(node, is_leaf=(idx == 0), priority=priority)
            if cost_scaled > eff_limit:
                return -1

            debt = self._debt_scaled(node, now_ns)
            cap_deficit = (debt + cost_scaled) - eff_limit
            if cap_deficit > 0:
                wait_cap = (cap_deficit + cfg.rate_per_sec - 1) // cfg.rate_per_sec
                if wait_cap > max_wait:
                    max_wait = wait_cap

            if cfg.priority_floor > 0 and priority < cfg.priority_floor:
                max_debt_non_congested = (4 * cfg.burst * NS_PER_SEC) // 5
                cong_deficit = debt - max_debt_non_congested
                if cong_deficit > 0:
                    wait_cong = (cong_deficit + cfg.rate_per_sec - 1) // cfg.rate_per_sec
                    if wait_cong > max_wait:
                        max_wait = wait_cong

        return max_wait

    def _try_consume(
        self,
        tenant_id: str,
        cost: int,
        now_ns: int,
        priority: int,
    ) -> tuple[bool, str, int, int]:
        """Evaluate and atomically consume along the ancestor chain.

        Returns (allowed, reason, borrowed, retry_after_ns).
        Does NOT mutate metrics counters; caller updates metrics appropriately.
        """
        chain_ids = self._chains[tenant_id]
        cost_scaled = cost * NS_PER_SEC

        # 1. Check impossible burst first
        for idx, tid in enumerate(chain_ids):
            node = self._nodes[tid]
            eff_limit = self._effective_limit_scaled(node, is_leaf=(idx == 0), priority=priority)
            if cost_scaled > eff_limit:
                return (False, "EXCEEDS_BURST", 0, -1)

        # 2. Check congestion priority shedding across the chain
        for tid in chain_ids:
            node = self._nodes[tid]
            if node.config.priority_floor > 0 and priority < node.config.priority_floor:
                if self._is_congested(node, now_ns):
                    retry = self._compute_retry_after_ns(chain_ids, cost, now_ns, priority)
                    return (False, "PRIORITY_SHED", 0, retry)

        # 3. Check capacity and borrowing across the entire chain before mutating anything
        borrowed = 0
        proposed_tats: list[tuple[_TenantNode, int]] = []
        for idx, tid in enumerate(chain_ids):
            node = self._nodes[tid]
            cfg = node.config
            scaled_now = now_ns * cfg.rate_per_sec
            debt = self._debt_scaled(node, now_ns)
            new_debt = debt + cost_scaled
            eff_limit = self._effective_limit_scaled(node, is_leaf=(idx == 0), priority=priority)

            if new_debt > eff_limit:
                retry = self._compute_retry_after_ns(chain_ids, cost, now_ns, priority)
                return (False, "RATE_LIMITED", 0, retry)

            if idx == 0 and new_debt > cfg.burst * NS_PER_SEC:
                prev_over = max(0, debt - cfg.burst * NS_PER_SEC)
                new_over = new_debt - cfg.burst * NS_PER_SEC
                borrowed_scaled = new_over - prev_over
                borrowed = (borrowed_scaled + NS_PER_SEC - 1) // NS_PER_SEC

            base_tat = node.tat_scaled if node.tat_scaled > scaled_now else scaled_now
            proposed_tats.append((node, base_tat + cost_scaled))

        # 4. Atomic commit across all nodes in chain
        for node, new_tat in proposed_tats:
            node.tat_scaled = new_tat

        return (True, "OK", borrowed, 0)

    def check_and_consume(
        self,
        tenant_id: str,
        cost: int,
        now_ns: int,
        priority: int = 1,
    ) -> dict[str, Any]:
        """Atomically evaluate and consume quota across tenant and all ancestors."""
        node = self._get_node(tenant_id)
        cost_val = _require_int(cost, "cost")
        now_val = _require_int(now_ns, "now_ns")
        prio_val = _require_int(priority, "priority")
        if cost_val <= 0:
            raise ValueError(f"cost must be > 0, got {cost_val}")
        if now_val < 0:
            raise ValueError(f"now_ns must be >= 0, got {now_val}")
        if prio_val < 0:
            raise ValueError(f"priority must be >= 0, got {prio_val}")

        self._expire_reservations(now_val)
        allowed, reason, borrowed, retry_after_ns = self._try_consume(
            tenant_id, cost_val, now_val, prio_val
        )
        if allowed:
            node.allowed += 1
            node.borrowed_total += borrowed
        else:
            node.denied += 1
            if reason == "PRIORITY_SHED":
                node.shed += 1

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
        """Atomically reserve quota with a TTL; returns reservation_id or None if denied."""
        node = self._get_node(tenant_id)
        cost_val = _require_int(cost, "cost")
        now_val = _require_int(now_ns, "now_ns")
        ttl_val = _require_int(ttl_ns, "ttl_ns")
        prio_val = _require_int(priority, "priority")
        if cost_val <= 0:
            raise ValueError(f"cost must be > 0, got {cost_val}")
        if now_val < 0:
            raise ValueError(f"now_ns must be >= 0, got {now_val}")
        if ttl_val <= 0:
            raise ValueError(f"ttl_ns must be > 0, got {ttl_val}")
        if prio_val < 0:
            raise ValueError(f"priority must be >= 0, got {prio_val}")

        self._expire_reservations(now_val)
        allowed, reason, borrowed, _ = self._try_consume(
            tenant_id, cost_val, now_val, prio_val
        )
        if not allowed:
            node.denied += 1
            if reason == "PRIORITY_SHED":
                node.shed += 1
            return None

        seq = self._next_res_seq
        self._next_res_seq += 1
        res_id = f"res-{seq}"
        self._reservations[res_id] = _Reservation(
            reservation_id=res_id,
            seq=seq,
            tenant_id=tenant_id,
            chain_ids=self._chains[tenant_id],
            reserved_cost=cost_val,
            borrowed=borrowed,
            created_at_ns=now_val,
            expires_at_ns=now_val + ttl_val,
            priority=prio_val,
            state="ACTIVE",
        )
        return res_id

    def commit(self, reservation_id: str, actual_cost: int, now_ns: int) -> bool:
        """Finalize an active reservation, refunding (reserved_cost - actual_cost) immediately."""
        actual_val = _require_int(actual_cost, "actual_cost")
        now_val = _require_int(now_ns, "now_ns")
        if now_val < 0:
            raise ValueError(f"now_ns must be >= 0, got {now_val}")

        self._expire_reservations(now_val)
        res = self._reservations.get(reservation_id)
        if res is None or res.state != "ACTIVE":
            return False
        if actual_val < 0 or actual_val > res.reserved_cost:
            return False

        refund = res.reserved_cost - actual_val
        if refund > 0:
            self._refund_chain(res.chain_ids, refund, now_val)

        res.state = "COMMITTED"
        node = self._nodes[res.tenant_id]
        node.allowed += 1
        final_borrowed = max(0, res.borrowed - refund)
        node.borrowed_total += final_borrowed
        return True

    def release(self, reservation_id: str, now_ns: int) -> bool:
        """Cancel an active reservation and refund its full reserved cost."""
        now_val = _require_int(now_ns, "now_ns")
        if now_val < 0:
            raise ValueError(f"now_ns must be >= 0, got {now_val}")

        self._expire_reservations(now_val)
        res = self._reservations.get(reservation_id)
        if res is None or res.state != "ACTIVE":
            return False

        self._refund_chain(res.chain_ids, res.reserved_cost, now_val)
        res.state = "RELEASED"
        return True

    def snapshot_metrics(self, now_ns: int) -> dict[str, dict[str, int]]:
        """Expire stale reservations and return per-tenant metrics snapshot."""
        now_val = _require_int(now_ns, "now_ns")
        if now_val < 0:
            raise ValueError(f"now_ns must be >= 0, got {now_val}")

        self._expire_reservations(now_val)
        active_counts: dict[str, int] = {tid: 0 for tid in self._nodes}
        for res in self._reservations.values():
            if res.state == "ACTIVE":
                active_counts[res.tenant_id] += 1

        snapshot: dict[str, dict[str, int]] = {}
        for tid in sorted(self._nodes):
            node = self._nodes[tid]
            avail_tokens = self._avail_scaled(node, now_val) // NS_PER_SEC
            snapshot[tid] = {
                "allowed": node.allowed,
                "denied": node.denied,
                "shed": node.shed,
                "borrowed_total": node.borrowed_total,
                "active_reservations": active_counts[tid],
                "available_tokens": avail_tokens,
            }
        return snapshot
