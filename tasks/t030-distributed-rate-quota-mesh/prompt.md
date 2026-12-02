# Hierarchical Multi-Tenant Exact-Integer GCRA & Atomic Reservation Quota Mesh (`quota_mesh.py`)

## Objective

Implement a zero-dependency **Hierarchical Multi-Tenant Exact-Integer GCRA & Atomic Reservation Quota Mesh** in `quota_mesh.py` using Python 3.11+ standard library only.

All timestamps, intervals, and retry delays use **exact integer nanoseconds (`int`)** with **zero floating-point drift** — even for rates that do not divide `1_000_000_000` evenly (such as `rate_per_sec = 3` or `rate_per_sec = 7`).

---

## Public API & Specification

### 1. Constants & Data Structures
```python
NS_PER_SEC: int = 1_000_000_000

@dataclass(frozen=True)
class TenantConfig:
    tenant_id: str
    parent_id: str | None
    rate_per_sec: int
    burst: int
    max_borrow: int = 0
    priority_floor: int = 0
```

### 2. `QuotaMesh` Constructor & Hierarchy Validation
```python
class QuotaMesh:
    def __init__(self, tenants: list[TenantConfig]) -> None: ...
```
Validate the tenant forest strictly on construction, raising `ValueError` on any violation:
- Duplicate or empty `tenant_id`.
- Unknown `parent_id` (parent not present in `tenants`).
- Any cycle in the parent chain (including self-parenting `parent_id == tenant_id` and multi-node cycles `A -> B -> A`).
- Non-positive `rate_per_sec <= 0` or `burst <= 0`, negative `max_borrow < 0` or `priority_floor < 0`, or non-integer (including `bool`) numeric config fields.

Every tenant starts with a **full** bucket (`available_tokens == burst`, `tat_scaled = 0`).

### 3. Exact-Integer GCRA Semantics (Zero Float Drift)
For a tenant with `rate_per_sec = R` and `burst = B`:
- Represent the Theoretical Arrival Time in scaled integer units `tat_scaled = TAT * R` (units of `1/R` ns), where one token costs `NS_PER_SEC = 1_000_000_000` scaled units.
- At timestamp `now_ns: int`, `scaled_now = now_ns * R`:
  - Current debt: `debt_scaled = max(0, tat_scaled - scaled_now)`.
  - Remaining burst headroom (without borrowing): `avail_scaled = max(0, B * NS_PER_SEC - debt_scaled)`.
  - Available whole tokens: `available_tokens = avail_scaled // NS_PER_SEC`.
- Consuming `cost` tokens advances `tat_scaled` to `max(tat_scaled, scaled_now) + cost * NS_PER_SEC` (equivalently `new_debt_scaled = debt_scaled + cost * NS_PER_SEC`).

### 4. Core Operations

All operations accept an explicit deterministic integer timestamp `now_ns: int` (`>= 0`) and first auto-expire any active reservations whose `expires_at_ns <= now_ns` in chronological order. Passing an unknown `tenant_id`, non-integer (`bool` / `float`) timestamps/costs, `now_ns < 0`, `cost <= 0`, `ttl_ns <= 0`, or `priority < 0` must raise `ValueError`.

#### Priority Convention
- **Higher integer `priority` means higher priority** (e.g., `priority=3` is critical/high priority, `priority=1` is default, `priority=0` is background/low priority).
- Under congestion on any node in `[tenant, ..., root]`, requests with `priority < node.priority_floor` are shed; requests with `priority >= node.priority_floor` are admitted if capacity permits.

#### `check_and_consume(tenant_id: str, cost: int, now_ns: int, priority: int = 1) -> dict[str, Any]`
Evaluates the full chain `[tenant, parent, ..., root]` **atomically**:
1. **Priority Shedding (Congestion Mode)**:
   - A node is in congestion mode when its pre-request remaining burst headroom is strictly below 20% of its `burst`, checked with exact integer math: `avail_scaled * 5 < burst * NS_PER_SEC`.
   - If any node in the chain is congested AND `priority < node.priority_floor`, reject immediately with:
     `{"allowed": False, "borrowed": 0, "retry_after_ns": retry_after_ns, "reason": "PRIORITY_SHED"}`
   - Increment `denied` and `shed` counters for `tenant_id`.
2. **Capacity Check & Hierarchical Borrowing**:
   - Let `node_0` be `tenant`. If `node_0` fits within its own burst (`debt_0 + cost * NS_PER_SEC <= node_0.burst * NS_PER_SEC`), `borrowed = 0`.
   - Otherwise, if `node_0` has a parent `node_1`, `node_0.max_borrow > 0`, `priority >= node_1.priority_floor`, AND `debt_0 + cost * NS_PER_SEC <= (node_0.burst + node_0.max_borrow) * NS_PER_SEC`, `node_0` may borrow the excess over its own burst from its parent:
     - `prev_over = max(0, debt_0 - node_0.burst * NS_PER_SEC)`
     - `new_over = (debt_0 + cost * NS_PER_SEC) - node_0.burst * NS_PER_SEC`
     - `borrowed = (new_over - prev_over + NS_PER_SEC - 1) // NS_PER_SEC`
   - Every ancestor `node_i` (`i >= 1`, from parent up to root) must have headroom for the full `cost` within its own burst (`debt_i + cost * NS_PER_SEC <= node_i.burst * NS_PER_SEC`).
3. **Atomic Commit or Rollback**:
   - If **every** node in the chain passes, atomically advance `tat_scaled` by `cost * NS_PER_SEC` on every node in the chain, increment `tenant_id`'s `allowed += 1` and `borrowed_total += borrowed`, and return:
     `{"allowed": True, "borrowed": borrowed, "retry_after_ns": 0, "reason": "OK"}`
   - If **any** node fails, mutate **ZERO** nodes' `tat_scaled`, increment `tenant_id`'s `denied += 1`, and return:
     - `{"allowed": False, "borrowed": 0, "retry_after_ns": retry_after_ns, "reason": "RATE_LIMITED"}` (or `reason="EXCEEDS_BURST"`, `retry_after_ns=-1` if `cost` exceeds a node's maximum possible capacity even when completely full).
4. **Exact `retry_after_ns`**:
   - For every denied request that can eventually succeed, `retry_after_ns` must be the **exact minimum integer nanoseconds** until retrying the same `(tenant_id, cost, priority)` would succeed (assuming no intervening traffic or reservation expirations): retrying at `now_ns + retry_after_ns - 1` MUST fail, and retrying at `now_ns + retry_after_ns` MUST succeed.

#### Atomic Multi-Tenant Reservations with TTL
- `reserve(tenant_id: str, cost: int, now_ns: int, ttl_ns: int, priority: int = 1) -> str | None`
  - Atomically checks and consumes `cost` along the entire ancestor chain (using the exact same GCRA, borrowing, and priority-shedding rules as `check_and_consume`).
  - If denied: increments `denied` (and `shed` if `PRIORITY_SHED`) and returns `None` without mutating any node's TAT.
  - If admitted: creates an active reservation expiring at `expires_at_ns = now_ns + ttl_ns` and returns its unique `reservation_id: str`.
- `commit(reservation_id: str, actual_cost: int, now_ns: int) -> bool`
  - First expires any reservations with `expires_at_ns <= now_ns`.
  - Returns `False` (no-op) if `reservation_id` is unknown, already committed/released/expired, or if `actual_cost < 0` or `actual_cost > reserved_cost`.
  - Otherwise marks the reservation committed, increments `tenant_id`'s `allowed += 1` (and adds finalized borrowed tokens to `borrowed_total`), and if `refund = reserved_cost - actual_cost > 0`, immediately refunds `refund` tokens to every node in the reservation's ancestor chain via `tat_scaled = max(now_ns * rate_per_sec, tat_scaled - refund * NS_PER_SEC)`. Returns `True`.
- `release(reservation_id: str, now_ns: int) -> bool`
  - First expires any reservations with `expires_at_ns <= now_ns`.
  - Returns `False` (no-op) if `reservation_id` is unknown or not currently active.
  - Otherwise marks the reservation released and refunds the full `reserved_cost` along the ancestor chain via `tat_scaled = max(now_ns * rate_per_sec, tat_scaled - reserved_cost * NS_PER_SEC)`. Returns `True`.
- **Automatic TTL Expiration**:
  - Whenever `now_ns >= res.expires_at_ns`, active reservation `res` automatically transitions to expired and refunds its full `reserved_cost` along its ancestor chain (evaluated at `res.expires_at_ns`).

#### `snapshot_metrics(now_ns: int) -> dict[str, dict[str, int]]`
- Auto-expires stale reservations up to `now_ns`, then returns a mapping `tenant_id -> metrics`:
  ```python
  {
      "allowed": int,              # total admitted check_and_consume + committed reservations
      "denied": int,               # total rejected requests (including PRIORITY_SHED)
      "shed": int,                 # requests rejected with reason == "PRIORITY_SHED"
      "borrowed_total": int,       # cumulative borrowed tokens from admitted/committed requests
      "active_reservations": int,  # currently active (unexpired, uncommitted, unreleased) reservations
      "available_tokens": int,     # exact integer whole tokens currently available without borrowing
  }
  ```

---

## Constraints

- **Zero third-party dependencies**: Python 3.11+ standard library only.
- **Zero floating-point arithmetic in GCRA core**: All TAT, debt, congestion threshold, refund, and `retry_after_ns` math must be exact integer arithmetic.
- Submit deliverable in `quota_mesh.py`.
