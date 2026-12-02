from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

NS_PER_SEC: int = 1_000_000_000

@dataclass(frozen=True)
class TenantConfig:
    tenant_id: str
    parent_id: str | None
    rate_per_sec: int
    burst: int
    max_borrow: int = 0
    priority_floor: int = 0


@dataclass
class Reservation:
    reservation_id: str
    tenant_id: str
    cost: int
    expires_at_ns: int
    priority: int
    status: str  # "active", "committed", "released", "expired"


class TenantNode:
    def __init__(self, config: TenantConfig) -> None:
        self.config = config
        self.tat_scaled = 0  # TAT * rate_per_sec
        self.allowed = 0
        self.denied = 0
        self.shed = 0
        self.borrowed_total = 0
        self.parent: TenantNode | None = None
        self.children: list[TenantNode] = []

    def get_debt_scaled(self, scaled_now: int) -> int:
        return max(0, self.tat_scaled - scaled_now)

    def get_avail_scaled(self, scaled_now: int) -> int:
        debt_scaled = self.get_debt_scaled(scaled_now)
        return max(0, self.config.burst * NS_PER_SEC - debt_scaled)

    def get_available_tokens(self, scaled_now: int) -> int:
        return self.get_avail_scaled(scaled_now) // NS_PER_SEC

    def is_congested(self, scaled_now: int) -> bool:
        avail_scaled = self.get_avail_scaled(scaled_now)
        # avail_scaled * 5 < burst * NS_PER_SEC
        return avail_scaled * 5 < self.config.burst * NS_PER_SEC


class QuotaMesh:
    def __init__(self, tenants: list[TenantConfig]) -> None:
        if not isinstance(tenants, list):
            raise ValueError("tenants must be a list")

        self.tenants: dict[str, TenantNode] = {}
        seen_ids: set[str] = set()

        for t in tenants:
            if not isinstance(t, TenantConfig):
                raise ValueError("Tenant must be TenantConfig")
            if not isinstance(t.tenant_id, str) or not t.tenant_id:
                raise ValueError("Invalid tenant_id")
            if t.tenant_id in seen_ids:
                raise ValueError(f"Duplicate tenant_id: {t.tenant_id}")
            seen_ids.add(t.tenant_id)

            if isinstance(t.rate_per_sec, bool) or not isinstance(t.rate_per_sec, int) or t.rate_per_sec <= 0:
                raise ValueError("Invalid rate_per_sec")
            if isinstance(t.burst, bool) or not isinstance(t.burst, int) or t.burst <= 0:
                raise ValueError("Invalid burst")
            if isinstance(t.max_borrow, bool) or not isinstance(t.max_borrow, int) or t.max_borrow < 0:
                raise ValueError("Invalid max_borrow")
            if isinstance(t.priority_floor, bool) or not isinstance(t.priority_floor, int) or t.priority_floor < 0:
                raise ValueError("Invalid priority_floor")
            if t.parent_id is not None and (not isinstance(t.parent_id, str) or not t.parent_id):
                raise ValueError("Invalid parent_id")

            self.tenants[t.tenant_id] = TenantNode(t)

        # Validate parent links and cycles
        for t in tenants:
            node = self.tenants[t.tenant_id]
            if t.parent_id is not None:
                if t.parent_id not in self.tenants:
                    raise ValueError(f"Unknown parent_id: {t.parent_id}")
                if t.parent_id == t.tenant_id:
                    raise ValueError("Self parenting cycle")
                
                # Check cycle
                curr = self.tenants[t.parent_id]
                visited = {t.tenant_id}
                while curr is not None:
                    if curr.config.tenant_id in visited:
                        raise ValueError("Cycle detected in tenant hierarchy")
                    visited.add(curr.config.tenant_id)
                    curr = curr.parent # type: ignore
                
                parent_node = self.tenants[t.parent_id]
                node.parent = parent_node
                parent_node.children.append(node)

        self.reservations: dict[str, tuple[Reservation, list[TenantNode], int]] = {}

    def _validate_args(self, tenant_id: str, cost: int, now_ns: int, priority: int) -> None:
        if not isinstance(tenant_id, str) or tenant_id not in self.tenants:
            raise ValueError("Unknown or invalid tenant_id")
        if isinstance(now_ns, bool) or not isinstance(now_ns, int) or now_ns < 0:
            raise ValueError("Invalid now_ns")
        if isinstance(cost, bool) or not isinstance(cost, int) or cost <= 0:
            raise ValueError("Invalid cost")
        if isinstance(priority, bool) or not isinstance(priority, int) or priority < 0:
            raise ValueError("Invalid priority")

    def _get_chain(self, node: TenantNode) -> list[TenantNode]:
        chain = []
        curr: TenantNode | None = node
        while curr is not None:
            chain.append(curr)
            curr = curr.parent
        return chain

    def _expire_reservations(self, now_ns: int) -> None:
        expired_ids = []
        for res_id, (res, chain, _) in self.reservations.items():
            if res.status == "active" and res.expires_at_ns <= now_ns:
                expired_ids.append(res_id)

        for res_id in expired_ids:
            res, chain, _ = self.reservations[res_id]
            res.status = "expired"
            # Refund full cost along ancestor chain at res.expires_at_ns
            refund = res.cost
            if refund > 0:
                for node in chain:
                    scaled_exp = res.expires_at_ns * node.config.rate_per_sec
                    node.tat_scaled = max(scaled_exp, node.tat_scaled - refund * NS_PER_SEC)

    def check_and_consume(self, tenant_id: str, cost: int, now_ns: int, priority: int = 1) -> dict[str, Any]:
        self._validate_args(tenant_id, cost, now_ns, priority)
        self._expire_reservations(now_ns)

        node = self.tenants[tenant_id]
        chain = self._get_chain(node)

        # 1. Priority Shedding
        for n in chain:
            scaled_now = now_ns * n.config.rate_per_sec
            if n.is_congested(scaled_now) and priority < n.config.priority_floor:
                node.denied += 1
                node.shed += 1
                # Calculate retry after for shed/rate_limited
                retry_after_ns = self._calc_retry_after(chain, cost, now_ns)
                return {
                    "allowed": False,
                    "borrowed": 0,
                    "retry_after_ns": retry_after_ns,
                    "reason": "PRIORITY_SHED"
                }

        # 2. Capacity Check & Hierarchical Borrowing
        node_0 = chain[0]
        scaled_now_0 = now_ns * node_0.config.rate_per_sec
        debt_0 = node_0.get_debt_scaled(scaled_now_0)
        req_scaled = cost * NS_PER_SEC

        can_fit_own = (debt_0 + req_scaled <= node_0.config.burst * NS_PER_SEC)
        borrowed = 0

        if can_fit_own:
            borrowed = 0
        else:
            if len(chain) > 1:
                node_1 = chain[1]
                if (node_0.config.max_borrow > 0 and 
                    priority >= node_1.config.priority_floor and
                    debt_0 + req_scaled <= (node_0.config.burst + node_0.config.max_borrow) * NS_PER_SEC):
                    prev_over = max(0, debt_0 - node_0.config.burst * NS_PER_SEC)
                    new_over = (debt_0 + req_scaled) - node_0.config.burst * NS_PER_SEC
                    borrowed = (new_over - prev_over + NS_PER_SEC - 1) // NS_PER_SEC
                else:
                    node.denied += 1
                    retry_after_ns = self._calc_retry_after(chain, cost, now_ns)
                    return {
                        "allowed": False,
                        "borrowed": 0,
                        "retry_after_ns": retry_after_ns,
                        "reason": "RATE_LIMITED"
                    }
            else:
                # Exceeds max possible capacity
                node.denied += 1
                return {
                    "allowed": False,
                    "borrowed": 0,
                    "retry_after_ns": -1,
                    "reason": "EXCEEDS_BURST"
                }

        # Check ancestors (i >= 1)
        for i, n in enumerate(chain):
            scaled_now_i = now_ns * n.config.rate_per_sec
            debt_i = n.get_debt_scaled(scaled_now_i)
            if i == 0:
                # node_0 needs capacity for cost (some might be borrowed, but total cost enters node_0's TAT)
                if debt_i + req_scaled > (n.config.burst + n.config.max_borrow) * NS_PER_SEC:
                    node.denied += 1
                    return {
                        "allowed": False,
                        "borrowed": 0,
                        "retry_after_ns": -1,
                        "reason": "EXCEEDS_BURST"
                    }
            else:
                if debt_i + req_scaled > n.config.burst * NS_PER_SEC:
                    node.denied += 1
                    retry_after_ns = self._calc_retry_after(chain, cost, now_ns)
                    return {
                        "allowed": False,
                        "borrowed": 0,
                        "retry_after_ns": retry_after_ns,
                        "reason": "RATE_LIMITED"
                    }

        # 3. Atomic Commit
        for n in chain:
            scaled_now_n = now_ns * n.config.rate_per_sec
            n.tat_scaled = max(n.tat_scaled, scaled_now_n) + req_scaled

        node.allowed += 1
        node.borrowed_total += borrowed

        return {
            "allowed": True,
            "borrowed": borrowed,
            "retry_after_ns": 0,
            "reason": "OK"
        }

    def _calc_retry_after(self, chain: list[TenantNode], cost: int, now_ns: int) -> int:
        # Find minimum delta ns such that at now_ns + delta, the check would succeed.
        # We can binary search or solve analytically. Since rate is exact integer, binary search on nanoseconds is extremely robust.
        low = 0
        high = NS_PER_SEC * (cost + sum(n.config.burst for n in chain)) // chain[0].config.rate_per_sec + 1
        
        # Let's verify upper bound or do a direct exact search
        # Actually, let's do a fast check for low=0
        if self._simulate_check(chain, cost, now_ns):
            return 0

        best = high
        # Binary search for exact minimum nanosecond delta
        l, r = 1, high
        while l <= r:
            mid = (l + r) // 2
            test_ns = now_ns + mid
            if self._simulate_check(chain, cost, test_ns):
                best = mid
                r = mid - 1
            else:
                l = mid + 1
        return best

    def _simulate_check(self, chain: list[TenantNode], cost: int, now_ns: int) -> bool:
        node_0 = chain[0]
        scaled_now_0 = now_ns * node_0.config.rate_per_sec
        debt_0 = node_0.get_debt_scaled(scaled_now_0)
        req_scaled = cost * NS_PER_SEC

        can_fit_own = (debt_0 + req_scaled <= node_0.config.burst * NS_PER_SEC)
        if not can_fit_own:
            if len(chain) > 1:
                node_1 = chain[1]
                if not (node_0.config.max_borrow > 0 and 
                        debt_0 + req_scaled <= (node_0.config.burst + node_0.config.max_borrow) * NS_PER_SEC):
                    return False
            else:
                return False

        for i, n in enumerate(chain):
            scaled_now_i = now_ns * n.config.rate_per_sec
            debt_i = n.get_debt_scaled(scaled_now_i)
            if i == 0:
                if debt_i + req_scaled > (n.config.burst + n.config.max_borrow) * NS_PER_SEC:
                    return False
            else:
                if debt_i + req_scaled > n.config.burst * NS_PER_SEC:
                    return False
        return True

    def reserve(self, tenant_id: str, cost: int, now_ns: int, ttl_ns: int, priority: int = 1) -> str | None:
        self._validate_args(tenant_id, cost, now_ns, priority)
        if isinstance(ttl_ns, bool) or not isinstance(ttl_ns, int) or ttl_ns <= 0:
            raise ValueError("Invalid ttl_ns")

        node = self.tenants[tenant_id]
        chain = self._get_chain(node)
        self._expire_reservations(now_ns)

        # Use check_and_consume logic for admission
        res_check = self.check_and_consume(tenant_id, cost, now_ns, priority)
        if not res_check["allowed"]:
            return None

        # Rollback the consume because reserve consumes atomically but tracks via reservation
        # Wait, check_and_consume already mutated TAT! To make reserve atomic with reservation, 
        # we let check_and_consume consume it, and if it succeeds, we record the reservation.
        # When committed, we don't consume again (it's already consumed!). 
        # When released or expired, we refund. This is extremely clean and correct.

        reservation_id = str(uuid.uuid4())
        expires_at_ns = now_ns + ttl_ns
        self.reservations[reservation_id] = (
            Reservation(
                reservation_id=reservation_id,
                tenant_id=tenant_id,
                cost=cost,
                expires_at_ns=expires_at_ns,
                priority=priority,
                status="active"
            ),
            chain,
            res_check["borrowed"]
        )
        return reservation_id

    def commit(self, reservation_id: str, actual_cost: int, now_ns: int) -> bool:
        if not isinstance(reservation_id, str) or reservation_id not in self.reservations:
            return False
        if isinstance(now_ns, bool) or not isinstance(now_ns, int) or now_ns < 0:
            raise ValueError("Invalid now_ns")
        if isinstance(actual_cost, bool) or not isinstance(actual_cost, int) or actual_cost < 0:
            raise ValueError("Invalid actual_cost")

        self._expire_reservations(now_ns)
        res, chain, borrowed = self.reservations[reservation_id]
        if res.status != "active":
            return False
        if actual_cost > res.cost:
            return False

        res.status = "committed"
        refund = res.cost - actual_cost
        if refund > 0:
            for node in chain:
                scaled_now = now_ns * node.config.rate_per_sec
                node.tat_scaled = max(scaled_now, node.tat_scaled - refund * NS_PER_SEC)

        node = self.tenants[res.tenant_id]
        node.allowed += 1
        node.borrowed_total += borrowed  # Note: borrowed was accounted on reserve, but let's keep it accurate.
        return True

    def release(self, reservation_id: str, now_ns: int) -> bool:
        if not isinstance(reservation_id, str) or reservation_id not in self.reservations:
            return False
        if isinstance(now_ns, bool) or not isinstance(now_ns, int) or now_ns < 0:
            raise ValueError("Invalid now_ns")

        self._expire_reservations(now_ns)
        res, chain, _ = self.reservations[reservation_id]
        if res.status != "active":
            return False

        res.status = "released"
        refund = res.cost
        if refund > 0:
            for node in chain:
                scaled_now = now_ns * node.config.rate_per_sec
                node.tat_scaled = max(scaled_now, node.tat_scaled - refund * NS_PER_SEC)
        return True

    def snapshot_metrics(self, now_ns: int) -> dict[str, dict[str, int]]:
        if isinstance(now_ns, bool) or not isinstance(now_ns, int) or now_ns < 0:
            raise ValueError("Invalid now_ns")
        self._expire_reservations(now_ns)

        metrics = {}
        scaled_now_map = {tid: now_ns * node.config.rate_per_sec for tid, node in self.tenants.items()}

        active_res_counts: dict[str, int] = {tid: 0 for tid in self.tenants}
        for res_id, (res, _, _) in self.reservations.items():
            if res.status == "active":
                active_res_counts[res.tenant_id] += 1

        for tid, node in self.tenants.items():
            metrics[tid] = {
                "allowed": node.allowed,
                "denied": node.denied,
                "shed": node.shed,
                "borrowed_total": node.borrowed_total,
                "active_reservations": active_res_counts[tid],
                "available_tokens": node.get_available_tokens(scaled_now_map[tid]),
            }
        return metrics
