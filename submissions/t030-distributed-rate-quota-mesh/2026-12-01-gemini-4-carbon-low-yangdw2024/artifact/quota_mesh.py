from __future__ import annotations

import heapq
from dataclasses import dataclass
from typing import Any

NS_PER_SEC: int = 1_000_000_000


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _ceil_div(num: int, den: int) -> int:
    return (num + den - 1) // den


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
        "tenant_id",
        "parent_id",
        "rate_per_sec",
        "burst",
        "max_borrow",
        "priority_floor",
        "parent",
        "chain",
        "tat_scaled",
        "allowed",
        "denied",
        "shed",
        "borrowed_total",
        "active_reservations",
    )

    def __init__(self, config: TenantConfig) -> None:
        self.config = config
        self.tenant_id = config.tenant_id
        self.parent_id = config.parent_id
        self.rate_per_sec = config.rate_per_sec
        self.burst = config.burst
        self.max_borrow = config.max_borrow
        self.priority_floor = config.priority_floor
        self.parent: _TenantNode | None = None
        self.chain: list[_TenantNode] = []
        self.tat_scaled: int = 0
        self.allowed: int = 0
        self.denied: int = 0
        self.shed: int = 0
        self.borrowed_total: int = 0
        self.active_reservations: int = 0


class _Reservation:
    __slots__ = (
        "reservation_id",
        "node",
        "reserved_cost",
        "pre_debt_0",
        "expires_at_ns",
        "seq",
        "active",
    )

    def __init__(
        self,
        reservation_id: str,
        node: _TenantNode,
        reserved_cost: int,
        pre_debt_0: int,
        expires_at_ns: int,
        seq: int,
    ) -> None:
        self.reservation_id = reservation_id
        self.node = node
        self.reserved_cost = reserved_cost
        self.pre_debt_0 = pre_debt_0
        self.expires_at_ns = expires_at_ns
        self.seq = seq
        self.active = True


class QuotaMesh:
    def __init__(self, tenants: list[TenantConfig]) -> None:
        if not isinstance(tenants, list):
            raise ValueError("tenants must be a list of TenantConfig")

        self._nodes: dict[str, _TenantNode] = {}

        for cfg in tenants:
            if not isinstance(cfg, TenantConfig):
                raise ValueError("All elements in tenants must be TenantConfig instances")
            if not isinstance(cfg.tenant_id, str) or not cfg.tenant_id:
                raise ValueError(f"Invalid or empty tenant_id: {cfg.tenant_id!r}")
            if cfg.tenant_id in self._nodes:
                raise ValueError(f"Duplicate tenant_id: {cfg.tenant_id!r}")
            if cfg.parent_id is not None and (
                not isinstance(cfg.parent_id, str) or not cfg.parent_id
            ):
                raise ValueError(f"Invalid parent_id: {cfg.parent_id!r}")
            if not _is_strict_int(cfg.rate_per_sec) or cfg.rate_per_sec <= 0:
                raise ValueError(f"rate_per_sec must be a positive int, got {cfg.rate_per_sec!r}")
            if not _is_strict_int(cfg.burst) or cfg.burst <= 0:
                raise ValueError(f"burst must be a positive int, got {cfg.burst!r}")
            if not _is_strict_int(cfg.max_borrow) or cfg.max_borrow < 0:
                raise ValueError(f"max_borrow must be a non-negative int, got {cfg.max_borrow!r}")
            if not _is_strict_int(cfg.priority_floor) or cfg.priority_floor < 0:
                raise ValueError(
                    f"priority_floor must be a non-negative int, got {cfg.priority_floor!r}"
                )

            self._nodes[cfg.tenant_id] = _TenantNode(cfg)

        # Validate parent references
        for node in self._nodes.values():
            if node.parent_id is not None:
                if node.parent_id not in self._nodes:
                    raise ValueError(
                        f"Unknown parent_id {node.parent_id!r} for tenant {node.tenant_id!r}"
                    )
                node.parent = self._nodes[node.parent_id]

        # Validate no cycles and precompute chains [node, parent, ..., root]
        visit_state: dict[str, int] = {}  # 0 = unvisited, 1 = visiting, 2 = visited
        for tid, node in self._nodes.items():
            if visit_state.get(tid, 0) == 0:
                path: list[_TenantNode] = []
                curr: _TenantNode | None = node
                while curr is not None:
                    st = visit_state.get(curr.tenant_id, 0)
                    if st == 1:
                        raise ValueError(
                            f"Cycle detected in tenant hierarchy involving {curr.tenant_id!r}"
                        )
                    if st == 2:
                        break
                    visit_state[curr.tenant_id] = 1
                    path.append(curr)
                    curr = curr.parent
                for p in path:
                    visit_state[p.tenant_id] = 2

            # Build chain
            chain: list[_TenantNode] = []
            c: _TenantNode | None = node
            while c is not None:
                chain.append(c)
                c = c.parent
            node.chain = chain

        self._reservations: dict[str, _Reservation] = {}
        self._expiry_heap: list[tuple[int, int, _Reservation]] = []
        self._res_seq: int = 0

    def _validate_now_ns(self, now_ns: Any) -> None:
        if not _is_strict_int(now_ns) or now_ns < 0:
            raise ValueError(f"now_ns must be an int >= 0, got {now_ns!r}")

    def _get_node(self, tenant_id: Any) -> _TenantNode:
        if not isinstance(tenant_id, str) or tenant_id not in self._nodes:
            raise ValueError(f"Unknown tenant_id: {tenant_id!r}")
        return self._nodes[tenant_id]

    def _expire_reservations(self, now_ns: int) -> None:
        heap = self._expiry_heap
        while heap and heap[0][0] <= now_ns:
            exp_ns, _, res = heapq.heappop(heap)
            if not res.active:
                continue
            res.active = False
            res.node.active_reservations -= 1
            refund_scaled = res.reserved_cost * NS_PER_SEC
            for ancestor in res.node.chain:
                scaled_exp = exp_ns * ancestor.rate_per_sec
                ancestor.tat_scaled = max(scaled_exp, ancestor.tat_scaled - refund_scaled)

    @staticmethod
    def _compute_borrowed(pre_debt_0: int, burst_0: int, cost: int) -> int:
        if cost <= 0:
            return 0
        burst_scaled = burst_0 * NS_PER_SEC
        cost_scaled = cost * NS_PER_SEC
        if pre_debt_0 + cost_scaled <= burst_scaled:
            return 0
        prev_over = max(0, pre_debt_0 - burst_scaled)
        new_over = (pre_debt_0 + cost_scaled) - burst_scaled
        return (new_over - prev_over + NS_PER_SEC - 1) // NS_PER_SEC

    def _evaluate_chain(
        self,
        node: _TenantNode,
        cost: int,
        now_ns: int,
        priority: int,
    ) -> tuple[bool, int, int, str, int]:
        """
        Evaluates admission on node.chain at now_ns without mutating state.
        Returns (allowed, borrowed, retry_after_ns, reason, debt_0).
        """
        chain = node.chain
        cost_scaled = cost * NS_PER_SEC

        # Compute current debts and check priority shedding (congestion mode)
        debts: list[int] = []
        shed = False
        for n in chain:
            scaled_now = now_ns * n.rate_per_sec
            debt = max(0, n.tat_scaled - scaled_now)
            debts.append(debt)
            burst_scaled = n.burst * NS_PER_SEC
            avail_scaled = max(0, burst_scaled - debt)
            # Congested when avail_scaled * 5 < burst * NS_PER_SEC
            if avail_scaled * 5 < burst_scaled and priority < n.priority_floor:
                shed = True

        # Max capacity limit for each node in the chain (when debt == 0)
        can_borrow = (
            node.parent is not None
            and node.max_borrow > 0
            and priority >= node.parent.priority_floor
        )
        max_cap_0 = (node.burst + node.max_borrow) if can_borrow else node.burst

        exceeds_burst = cost > max_cap_0
        if not exceeds_burst:
            for anc in chain[1:]:
                if cost > anc.burst:
                    exceeds_burst = True
                    break

        if shed:
            if exceeds_burst:
                return False, 0, -1, "PRIORITY_SHED", debts[0]
            retry_after_ns = self._compute_retry_after_ns(chain, cost_scaled, now_ns, priority, max_cap_0)
            return False, 0, retry_after_ns, "PRIORITY_SHED", debts[0]

        if exceeds_burst:
            return False, 0, -1, "EXCEEDS_BURST", debts[0]

        # Check current capacity along the chain
        max_cap_0_scaled = max_cap_0 * NS_PER_SEC
        capacity_ok = debts[0] + cost_scaled <= max_cap_0_scaled
        if capacity_ok:
            for idx in range(1, len(chain)):
                if debts[idx] + cost_scaled > chain[idx].burst * NS_PER_SEC:
                    capacity_ok = False
                    break

        if not capacity_ok:
            retry_after_ns = self._compute_retry_after_ns(chain, cost_scaled, now_ns, priority, max_cap_0)
            return False, 0, retry_after_ns, "RATE_LIMITED", debts[0]

        borrowed = self._compute_borrowed(debts[0], node.burst, cost)
        return True, borrowed, 0, "OK", debts[0]

    @staticmethod
    def _compute_retry_after_ns(
        chain: list[_TenantNode],
        cost_scaled: int,
        now_ns: int,
        priority: int,
        max_cap_0: int,
    ) -> int:
        """
        Computes exact minimum delta_ns >= 1 such that at t = now_ns + delta_ns:
        1) Every node in chain with priority < n.priority_floor is NOT congested:
           avail_scaled(t) * 5 >= burst * NS_PER_SEC
        2) Every node in chain has sufficient capacity headroom:
           debt_0(t) + cost_scaled <= max_cap_0 * NS_PER_SEC
           debt_i(t) + cost_scaled <= burst_i * NS_PER_SEC  for i >= 1
        """
        max_delta = 0

        for idx, n in enumerate(chain):
            r = n.rate_per_sec
            scaled_now = now_ns * r
            debt = max(0, n.tat_scaled - scaled_now)
            burst_scaled = n.burst * NS_PER_SEC

            # 1) Shedding constraint if priority < priority_floor
            if priority < n.priority_floor:
                # Need avail_scaled(t) * 5 >= burst_scaled
                # Since burst >= 1 and NS_PER_SEC > 0, burst_scaled > 0, so avail_scaled(t) > 0,
                # which means burst_scaled - debt(t) >= ceil(burst_scaled / 5),
                # i.e. 5 * (burst_scaled - debt(t)) >= burst_scaled <=> 5 * debt(t) <= 4 * burst_scaled
                # <=> debt(t) <= (4 * burst_scaled) // 5.
                max_allowed_debt_shed = (4 * burst_scaled) // 5
                if debt > max_allowed_debt_shed:
                    needed_reduction = debt - max_allowed_debt_shed
                    delta_shed = _ceil_div(needed_reduction, r)
                    if delta_shed > max_delta:
                        max_delta = delta_shed

            # 2) Capacity constraint
            cap_scaled = (max_cap_0 * NS_PER_SEC) if idx == 0 else burst_scaled
            max_allowed_debt_cap = cap_scaled - cost_scaled
            # Caller guarantees max_allowed_debt_cap >= 0 (not EXCEEDS_BURST)
            if debt > max_allowed_debt_cap:
                needed_reduction = debt - max_allowed_debt_cap
                delta_cap = _ceil_div(needed_reduction, r)
                if delta_cap > max_delta:
                    max_delta = delta_cap

        return max_delta

    def check_and_consume(
        self,
        tenant_id: str,
        cost: int,
        now_ns: int,
        priority: int = 1,
    ) -> dict[str, Any]:
        self._validate_now_ns(now_ns)
        node = self._get_node(tenant_id)
        if not _is_strict_int(cost) or cost <= 0:
            raise ValueError(f"cost must be an int > 0, got {cost!r}")
        if not _is_strict_int(priority) or priority < 0:
            raise ValueError(f"priority must be an int >= 0, got {priority!r}")

        self._expire_reservations(now_ns)

        allowed, borrowed, retry_after_ns, reason, _ = self._evaluate_chain(
            node, cost, now_ns, priority
        )

        if not allowed:
            node.denied += 1
            if reason == "PRIORITY_SHED":
                node.shed += 1
            return {
                "allowed": False,
                "borrowed": 0,
                "retry_after_ns": retry_after_ns,
                "reason": reason,
            }

        cost_scaled = cost * NS_PER_SEC
        for anc in node.chain:
            scaled_now = now_ns * anc.rate_per_sec
            anc.tat_scaled = max(anc.tat_scaled, scaled_now) + cost_scaled

        node.allowed += 1
        node.borrowed_total += borrowed
        return {
            "allowed": True,
            "borrowed": borrowed,
            "retry_after_ns": 0,
            "reason": "OK",
        }

    def reserve(
        self,
        tenant_id: str,
        cost: int,
        now_ns: int,
        ttl_ns: int,
        priority: int = 1,
    ) -> str | None:
        self._validate_now_ns(now_ns)
        node = self._get_node(tenant_id)
        if not _is_strict_int(cost) or cost <= 0:
            raise ValueError(f"cost must be an int > 0, got {cost!r}")
        if not _is_strict_int(ttl_ns) or ttl_ns <= 0:
            raise ValueError(f"ttl_ns must be an int > 0, got {ttl_ns!r}")
        if not _is_strict_int(priority) or priority < 0:
            raise ValueError(f"priority must be an int >= 0, got {priority!r}")

        self._expire_reservations(now_ns)

        allowed, _, _, reason, pre_debt_0 = self._evaluate_chain(
            node, cost, now_ns, priority
        )

        if not allowed:
            node.denied += 1
            if reason == "PRIORITY_SHED":
                node.shed += 1
            return None

        cost_scaled = cost * NS_PER_SEC
        for anc in node.chain:
            scaled_now = now_ns * anc.rate_per_sec
            anc.tat_scaled = max(anc.tat_scaled, scaled_now) + cost_scaled

        self._res_seq += 1
        seq = self._res_seq
        res_id = f"res_{seq}"
        expires_at_ns = now_ns + ttl_ns

        res = _Reservation(
            reservation_id=res_id,
            node=node,
            reserved_cost=cost,
            pre_debt_0=pre_debt_0,
            expires_at_ns=expires_at_ns,
            seq=seq,
        )
        self._reservations[res_id] = res
        node.active_reservations += 1
        heapq.heappush(self._expiry_heap, (expires_at_ns, seq, res))
        return res_id

    def commit(self, reservation_id: str, actual_cost: int, now_ns: int) -> bool:
        self._validate_now_ns(now_ns)
        if not _is_strict_int(actual_cost):
            raise ValueError(f"actual_cost must be an int, got {actual_cost!r}")
        if not isinstance(reservation_id, str):
            raise ValueError(f"reservation_id must be a str, got {reservation_id!r}")

        self._expire_reservations(now_ns)

        res = self._reservations.get(reservation_id)
        if res is None or not res.active:
            return False
        if actual_cost < 0 or actual_cost > res.reserved_cost:
            return False

        res.active = False
        node = res.node
        node.active_reservations -= 1

        refund = res.reserved_cost - actual_cost
        if refund > 0:
            refund_scaled = refund * NS_PER_SEC
            for anc in node.chain:
                scaled_now = now_ns * anc.rate_per_sec
                anc.tat_scaled = max(scaled_now, anc.tat_scaled - refund_scaled)

        final_borrowed = self._compute_borrowed(res.pre_debt_0, node.burst, actual_cost)
        node.allowed += 1
        node.borrowed_total += final_borrowed
        return True

    def release(self, reservation_id: str, now_ns: int) -> bool:
        self._validate_now_ns(now_ns)
        if not isinstance(reservation_id, str):
            raise ValueError(f"reservation_id must be a str, got {reservation_id!r}")

        self._expire_reservations(now_ns)

        res = self._reservations.get(reservation_id)
        if res is None or not res.active:
            return False

        res.active = False
        node = res.node
        node.active_reservations -= 1

        refund_scaled = res.reserved_cost * NS_PER_SEC
        for anc in node.chain:
            scaled_now = now_ns * anc.rate_per_sec
            anc.tat_scaled = max(scaled_now, anc.tat_scaled - refund_scaled)

        return True

    def snapshot_metrics(self, now_ns: int) -> dict[str, dict[str, int]]:
        self._validate_now_ns(now_ns)
        self._expire_reservations(now_ns)

        snapshot: dict[str, dict[str, int]] = {}
        for tid, node in self._nodes.items():
            scaled_now = now_ns * node.rate_per_sec
            debt_scaled = max(0, node.tat_scaled - scaled_now)
            avail_scaled = max(0, node.burst * NS_PER_SEC - debt_scaled)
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
