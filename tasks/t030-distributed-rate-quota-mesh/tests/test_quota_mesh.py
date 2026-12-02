"""Rigorous 22-test suite for Hierarchical Exact-Integer GCRA Quota Mesh (T-030)."""
from __future__ import annotations

import ast
import inspect
import random
import sys
from pathlib import Path

import pytest

import quota_mesh
from quota_mesh import NS_PER_SEC, QuotaMesh, TenantConfig


def test_01_ast_zero_third_party_imports():
    src = Path(inspect.getfile(quota_mesh)).read_text(encoding="utf-8")
    tree = ast.parse(src)
    stdlib = sys.stdlib_module_names
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                assert top in stdlib, f"Third-party import disallowed: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            assert top in stdlib, f"Third-party import disallowed: {node.module}"


def test_02_tree_validation_rejects_cycles_unknown_parents_and_bad_params():
    # Empty list
    with pytest.raises(ValueError):
        QuotaMesh([])

    # Duplicate tenant_id
    with pytest.raises(ValueError):
        QuotaMesh([
            TenantConfig("root", None, 10, 10),
            TenantConfig("root", None, 20, 20),
        ])

    # Unknown parent
    with pytest.raises(ValueError):
        QuotaMesh([TenantConfig("child", "missing_parent", 10, 10)])

    # Self-cycle
    with pytest.raises(ValueError):
        QuotaMesh([TenantConfig("a", "a", 10, 10)])

    # 3-node cycle A -> B -> C -> A
    with pytest.raises(ValueError):
        QuotaMesh([
            TenantConfig("a", "c", 10, 10),
            TenantConfig("b", "a", 10, 10),
            TenantConfig("c", "b", 10, 10),
        ])

    # Invalid numeric parameters (<=0 rate/burst, negative borrow/floor, bool)
    for kwargs in [
        {"rate_per_sec": 0, "burst": 10},
        {"rate_per_sec": -5, "burst": 10},
        {"rate_per_sec": 10, "burst": 0},
        {"rate_per_sec": 10, "burst": -1},
        {"rate_per_sec": 10, "burst": 10, "max_borrow": -1},
        {"rate_per_sec": 10, "burst": 10, "priority_floor": -1},
        {"rate_per_sec": True, "burst": 10},
    ]:
        with pytest.raises(ValueError):
            TenantConfig("x", None, **kwargs)


def test_03_single_tenant_exact_integer_gcra_basic_burst_and_refill():
    mesh = QuotaMesh([TenantConfig("api", None, rate_per_sec=10, burst=5)])
    # Initial bucket is full (5 tokens)
    r1 = mesh.check_and_consume("api", cost=5, now_ns=0)
    assert r1 == {"allowed": True, "borrowed": 0, "retry_after_ns": 0, "reason": "OK"}

    # Immediately denied with exact 100_000_000 ns retry for cost=1 at rate=10/s
    r2 = mesh.check_and_consume("api", cost=1, now_ns=0)
    assert r2["allowed"] is False
    assert r2["reason"] == "RATE_LIMITED"
    assert r2["retry_after_ns"] == 100_000_000

    # At 99_999_999 ns still denied; at 100_000_000 ns allowed
    assert mesh.check_and_consume("api", cost=1, now_ns=99_999_999)["allowed"] is False
    assert mesh.check_and_consume("api", cost=1, now_ns=100_000_000)["allowed"] is True


def test_04_exact_non_divisible_gcra_rate_3_over_300_ticks_zero_float_drift():
    """Rate=3/s does not divide 1e9 evenly; over 300 ticks there must be ZERO drift."""
    mesh = QuotaMesh([TenantConfig("t3", None, rate_per_sec=3, burst=2)])

    # Consume initial full burst (2 tokens) at t = 0 so TAT stays active (no idle clamping)
    assert mesh.check_and_consume("t3", cost=2, now_ns=0)["allowed"] is True

    # Over 300 exact rational ticks k=1..300 (k/3 seconds),
    # exact ceiling timestamp is (k * NS_PER_SEC + 2) // 3.
    # At exact timestamp - 1 ns it MUST fail with retry_after_ns == 1;
    # at exact timestamp it MUST succeed with zero cumulative drift across all 300 ticks!
    for k in range(1, 301):
        exact_t = (k * NS_PER_SEC + 2) // 3
        deny = mesh.check_and_consume("t3", cost=1, now_ns=exact_t - 1)
        assert deny["allowed"] is False, f"Drift at tick {k}: allowed 1 ns too early!"
        assert deny["retry_after_ns"] == 1

        allow = mesh.check_and_consume("t3", cost=1, now_ns=exact_t)
        assert allow["allowed"] is True, f"Drift at tick {k}: denied at exact boundary!"

    # At tick 300, exact_t == 100_000_000_000 ns (100.000000000 s exact).
    # Total allowed requests: 1 (initial burst of 2) + 300 = 301; denials: 300.
    snap = mesh.snapshot_metrics(100 * NS_PER_SEC)
    assert snap["t3"]["allowed"] == 301
    assert snap["t3"]["denied"] == 300
    assert snap["t3"]["available_tokens"] == 0


def test_05_exact_retry_after_ns_boundary_minus_1_fails_exact_succeeds():
    for rate in (3, 7, 13, 29):
        mesh = QuotaMesh([TenantConfig("svc", None, rate_per_sec=rate, burst=4)])
        assert mesh.check_and_consume("svc", cost=4, now_ns=123_456)["allowed"] is True

        for cost in (1, 2, 3, 4):
            probe_t = 123_456 + 17_777
            res = mesh.check_and_consume("svc", cost=cost, now_ns=probe_t)
            assert res["allowed"] is False
            wait = res["retry_after_ns"]
            assert isinstance(wait, int) and wait > 0

            # Must fail 1 ns before retry_after_ns
            early = mesh.check_and_consume("svc", cost=cost, now_ns=probe_t + wait - 1)
            assert early["allowed"] is False, f"rate={rate}, cost={cost} succeeded 1ns early"
            assert early["retry_after_ns"] == 1

            # Must succeed at exact retry_after_ns (test on fresh equivalent state)
            m2 = QuotaMesh([TenantConfig("svc", None, rate_per_sec=rate, burst=4)])
            assert m2.check_and_consume("svc", cost=4, now_ns=123_456)["allowed"] is True
            ok = m2.check_and_consume("svc", cost=cost, now_ns=probe_t + wait)
            assert ok["allowed"] is True, f"rate={rate}, cost={cost} failed at exact retry_after_ns"


def test_06_hierarchical_atomic_rollback_when_root_rejects():
    mesh = QuotaMesh([
        TenantConfig("root", None, rate_per_sec=10, burst=10),
        TenantConfig("team_a", "root", rate_per_sec=10, burst=10),
        TenantConfig("team_b", "root", rate_per_sec=10, burst=10),
        TenantConfig("svc_a1", "team_a", rate_per_sec=10, burst=10),
    ])
    # Drain 8 tokens from root via team_b -> root has 2 left, team_a & svc_a1 still have 10
    assert mesh.check_and_consume("team_b", cost=8, now_ns=0)["allowed"] is True

    # svc_a1 requests cost=5 -> root only has 2 -> MUST REJECT atomically!
    res = mesh.check_and_consume("svc_a1", cost=5, now_ns=0)
    assert res["allowed"] is False
    assert res["reason"] == "RATE_LIMITED"
    assert res["retry_after_ns"] == 300_000_000

    # Atomic rollback: neither svc_a1 nor team_a nor root was mutated!
    snap = mesh.snapshot_metrics(0)
    assert snap["svc_a1"]["available_tokens"] == 10
    assert snap["team_a"]["available_tokens"] == 10
    assert snap["root"]["available_tokens"] == 2
    assert snap["svc_a1"]["denied"] == 1
    assert snap["svc_a1"]["allowed"] == 0


def test_07_hierarchical_atomic_rollback_when_middle_parent_rejects():
    mesh = QuotaMesh([
        TenantConfig("root", None, rate_per_sec=100, burst=100),
        TenantConfig("mid", "root", rate_per_sec=10, burst=5),
        TenantConfig("leaf", "mid", rate_per_sec=50, burst=20),
    ])
    # Consume 4 via leaf -> root=96, mid=1, leaf=16
    assert mesh.check_and_consume("leaf", cost=4, now_ns=0)["allowed"] is True
    # Request 3 via leaf -> mid rejects (only 1 left); leaf and root must stay untouched!
    res = mesh.check_and_consume("leaf", cost=3, now_ns=0)
    assert res["allowed"] is False
    snap = mesh.snapshot_metrics(0)
    assert snap["root"]["available_tokens"] == 96
    assert snap["mid"]["available_tokens"] == 1
    assert snap["leaf"]["available_tokens"] == 16


def test_08_multi_level_exact_retry_after_ns_picks_bottleneck_ancestor():
    mesh = QuotaMesh([
        TenantConfig("root", None, rate_per_sec=3, burst=6),
        TenantConfig("team", "root", rate_per_sec=7, burst=6),
        TenantConfig("svc", "team", rate_per_sec=10, burst=6),
    ])
    # Drain all 6 across the chain
    assert mesh.check_and_consume("svc", cost=6, now_ns=0)["allowed"] is True

    # Request cost=2 at t=0: root (rate=3) needs ceil(2e9/3)=666_666_667ns (bottleneck!)
    res = mesh.check_and_consume("svc", cost=2, now_ns=0)
    assert res["allowed"] is False
    wait = res["retry_after_ns"]
    assert wait == 666_666_667
    assert mesh.check_and_consume("svc", cost=2, now_ns=wait - 1)["allowed"] is False
    assert mesh.check_and_consume("svc", cost=2, now_ns=wait)["allowed"] is True


def test_09_hierarchical_borrowing_succeeds_within_max_borrow():
    mesh = QuotaMesh([
        TenantConfig("parent", None, rate_per_sec=100, burst=30, priority_floor=1),
        TenantConfig("child", "parent", rate_per_sec=10, burst=10, max_borrow=5),
    ])
    # Exhaust child's own burst (10)
    r1 = mesh.check_and_consume("child", cost=10, now_ns=0, priority=1)
    assert r1 == {"allowed": True, "borrowed": 0, "retry_after_ns": 0, "reason": "OK"}

    # Borrow full 5 from parent (priority 1 >= parent.priority_floor 1, parent has 20 left)
    r2 = mesh.check_and_consume("child", cost=5, now_ns=0, priority=1)
    assert r2 == {"allowed": True, "borrowed": 5, "retry_after_ns": 0, "reason": "OK"}

    snap = mesh.snapshot_metrics(0)
    assert snap["child"]["borrowed_total"] == 5
    assert snap["child"]["available_tokens"] == 0
    assert snap["parent"]["available_tokens"] == 15


def test_10_hierarchical_borrowing_partial_excess_and_cap_enforcement():
    mesh = QuotaMesh([
        TenantConfig("parent", None, rate_per_sec=100, burst=50),
        TenantConfig("child", "parent", rate_per_sec=10, burst=10, max_borrow=5),
    ])
    # Consume 8 (2 own tokens left)
    assert mesh.check_and_consume("child", cost=8, now_ns=0)["borrowed"] == 0
    # Consume 5: 2 own + 3 borrowed
    r2 = mesh.check_and_consume("child", cost=5, now_ns=0)
    assert r2["allowed"] is True and r2["borrowed"] == 3

    # Attempting 3 more would exceed max_borrow (3 + 3 = 6 > 5) -> DENIED
    r3 = mesh.check_and_consume("child", cost=3, now_ns=0)
    assert r3["allowed"] is False and r3["reason"] == "RATE_LIMITED"
    # Attempting 2 more hits exact max_borrow cap (3 + 2 = 5 <= 5) -> ALLOWED
    r4 = mesh.check_and_consume("child", cost=2, now_ns=0)
    assert r4["allowed"] is True and r4["borrowed"] == 2
    # Any further token at t=0 is denied
    r5 = mesh.check_and_consume("child", cost=1, now_ns=0)
    assert r5["allowed"] is False
    assert mesh.snapshot_metrics(0)["child"]["borrowed_total"] == 5


def test_11_hierarchical_borrowing_blocked_when_parent_lacks_headroom_or_priority_too_low():
    # Case A: priority < parent.priority_floor blocks borrowing even when parent is NOT congested
    mesh_a = QuotaMesh([
        TenantConfig("parent", None, rate_per_sec=100, burst=50, priority_floor=2),
        TenantConfig("child", "parent", rate_per_sec=10, burst=10, max_borrow=5),
    ])
    assert mesh_a.check_and_consume("child", cost=10, now_ns=0, priority=1)["allowed"] is True
    # Priority 1 < parent priority_floor 2 -> cannot borrow!
    r_low = mesh_a.check_and_consume("child", cost=2, now_ns=0, priority=1)
    assert r_low["allowed"] is False
    assert r_low["reason"] == "RATE_LIMITED"
    # Priority 2 >= parent priority_floor 2 -> CAN borrow!
    r_hi = mesh_a.check_and_consume("child", cost=2, now_ns=0, priority=2)
    assert r_hi["allowed"] is True and r_hi["borrowed"] == 2

    # Case B: parent lacks headroom for full cost -> borrowing fails atomically
    mesh_b = QuotaMesh([
        TenantConfig("parent", None, rate_per_sec=100, burst=12),
        TenantConfig("child", "parent", rate_per_sec=10, burst=10, max_borrow=5),
    ])
    assert mesh_b.check_and_consume("child", cost=10, now_ns=0)["allowed"] is True
    # Parent only has 2 left, child wants 3 (within max_borrow=5, but parent lacks headroom)
    r_deny = mesh_b.check_and_consume("child", cost=3, now_ns=0)
    assert r_deny["allowed"] is False
    assert mesh_b.snapshot_metrics(0)["parent"]["available_tokens"] == 2


def test_12_congestion_priority_shedding_high_passes_low_shed():
    mesh = QuotaMesh([
        TenantConfig("root", None, rate_per_sec=10, burst=100, priority_floor=2),
        TenantConfig("svc", "root", rate_per_sec=100, burst=100),
    ])
    # Drain root to exactly 20 available tokens (20% of 100 -> NOT strictly below 20%)
    assert mesh.check_and_consume("svc", cost=80, now_ns=0, priority=3)["allowed"] is True
    # At exactly 20%, low-priority request still passes (drops root to 19%)
    r_border = mesh.check_and_consume("svc", cost=1, now_ns=0, priority=0)
    assert r_border["allowed"] is True

    # Now root has 19/100 (< 20%) -> CONGESTION MODE!
    # Low-priority (priority=0 and priority=1 < floor 2) MUST be shed
    for low_p in (0, 1):
        shed = mesh.check_and_consume("svc", cost=1, now_ns=0, priority=low_p)
        assert shed["allowed"] is False
        assert shed["reason"] == "PRIORITY_SHED"
        assert shed["retry_after_ns"] > 0

    # High-priority (priority=2 and priority=3 >= floor 2) MUST still succeed!
    for hi_p in (2, 3):
        ok = mesh.check_and_consume("svc", cost=1, now_ns=0, priority=hi_p)
        assert ok["allowed"] is True and ok["reason"] == "OK"

    snap = mesh.snapshot_metrics(0)
    assert snap["svc"]["shed"] == 2
    assert snap["svc"]["denied"] == 2
    assert snap["root"]["available_tokens"] == 17


def test_13_congestion_priority_shedding_exact_retry_after_ns():
    # Non-divisible rate=3, burst=7 -> 20% headroom = 1.4 tokens (max non-congested debt = 5.6 tokens)
    mesh = QuotaMesh([
        TenantConfig("root", None, rate_per_sec=3, burst=7, priority_floor=2),
        TenantConfig("child", "root", rate_per_sec=100, burst=50),
    ])
    # Consume 6 tokens -> root debt = 6.0 > 5.6 (avail = 1.0 < 1.4 -> CONGESTED)
    assert mesh.check_and_consume("child", cost=6, now_ns=0, priority=2)["allowed"] is True

    # Low-priority (priority=0) wants cost=1 -> shed with exact wait to drop debt from 6.0 to 5.6 (0.4 tokens at rate=3 -> ceil(0.4e9/3) = 133_333_334ns)
    shed = mesh.check_and_consume("child", cost=1, now_ns=0, priority=0)
    assert shed["allowed"] is False
    assert shed["reason"] == "PRIORITY_SHED"
    wait = shed["retry_after_ns"]
    assert wait == 133_333_334

    # 1 ns before retry_after_ns: still shed!
    assert mesh.check_and_consume("child", cost=1, now_ns=wait - 1, priority=0)["reason"] == "PRIORITY_SHED"
    # At exact retry_after_ns: succeeds!
    assert mesh.check_and_consume("child", cost=1, now_ns=wait, priority=0)["allowed"] is True


def test_14_reservation_commit_full_and_partial_refund():
    mesh = QuotaMesh([
        TenantConfig("root", None, rate_per_sec=10, burst=20),
        TenantConfig("team", "root", rate_per_sec=10, burst=15),
        TenantConfig("svc", "team", rate_per_sec=10, burst=10),
    ])
    res_id = mesh.reserve("svc", cost=8, now_ns=0, ttl_ns=1_000_000)
    assert isinstance(res_id, str)
    snap_res = mesh.snapshot_metrics(0)
    assert snap_res["svc"]["available_tokens"] == 2
    assert snap_res["team"]["available_tokens"] == 7
    assert snap_res["root"]["available_tokens"] == 12
    assert snap_res["svc"]["active_reservations"] == 1

    # Partial commit: actual_cost=3 -> immediately refunds 5 across all 3 levels
    assert mesh.commit(res_id, actual_cost=3, now_ns=0) is True
    snap_after = mesh.snapshot_metrics(0)
    assert snap_after["svc"]["available_tokens"] == 7
    assert snap_after["team"]["available_tokens"] == 12
    assert snap_after["root"]["available_tokens"] == 17
    assert snap_after["svc"]["active_reservations"] == 0
    assert snap_after["svc"]["allowed"] == 1


def test_15_reservation_commit_rejects_over_cost_and_negative_without_mutating():
    mesh = QuotaMesh([TenantConfig("svc", None, rate_per_sec=10, burst=10)])
    res_id = mesh.reserve("svc", cost=5, now_ns=0, ttl_ns=10_000)
    assert res_id is not None

    # Invalid actual_cost (> reserved or < 0) returns False without closing reservation
    assert mesh.commit(res_id, actual_cost=6, now_ns=100) is False
    assert mesh.commit(res_id, actual_cost=-1, now_ns=100) is False
    assert mesh.snapshot_metrics(100)["svc"]["active_reservations"] == 1

    # Valid commit still succeeds afterwards
    assert mesh.commit(res_id, actual_cost=5, now_ns=200) is True
    assert mesh.snapshot_metrics(200)["svc"]["active_reservations"] == 0


def test_16_reservation_release_full_refund_across_hierarchy():
    mesh = QuotaMesh([
        TenantConfig("root", None, rate_per_sec=10, burst=20),
        TenantConfig("svc", "root", rate_per_sec=10, burst=10),
    ])
    res_id = mesh.reserve("svc", cost=9, now_ns=0, ttl_ns=5_000_000)
    assert res_id is not None
    assert mesh.snapshot_metrics(0)["svc"]["available_tokens"] == 1
    assert mesh.snapshot_metrics(0)["root"]["available_tokens"] == 11

    assert mesh.release(res_id, now_ns=0) is True
    snap = mesh.snapshot_metrics(0)
    assert snap["svc"]["available_tokens"] == 10
    assert snap["root"]["available_tokens"] == 20
    assert snap["svc"]["active_reservations"] == 0
    assert snap["svc"]["allowed"] == 0


def test_17_reservation_ttl_expiration_auto_refunds_at_exact_boundary():
    mesh = QuotaMesh([
        TenantConfig("root", None, rate_per_sec=1, burst=10),
        TenantConfig("svc", "root", rate_per_sec=1, burst=10),
    ])
    # Reserve 10 tokens at t=1000 with ttl=500 -> expires_at = 1500
    res_id = mesh.reserve("svc", cost=10, now_ns=1000, ttl_ns=500)
    assert res_id is not None

    # At t=1499 (1 ns before expiration): reservation still active, bucket exhausted
    assert mesh.check_and_consume("svc", cost=1, now_ns=1499)["allowed"] is False
    assert mesh.snapshot_metrics(1499)["svc"]["active_reservations"] == 1

    # At exact t=1500: reservation expires and refunds full 10 tokens across chain!
    snap = mesh.snapshot_metrics(1500)
    assert snap["svc"]["active_reservations"] == 0
    assert snap["svc"]["available_tokens"] == 10
    assert snap["root"]["available_tokens"] == 10

    # Late commit and release must return False
    assert mesh.commit(res_id, actual_cost=5, now_ns=1500) is False
    assert mesh.release(res_id, now_ns=1500) is False


def test_18_reservation_idempotent_double_commit_and_double_release():
    mesh = QuotaMesh([TenantConfig("svc", None, rate_per_sec=10, burst=10)])
    # Consume 4 permanently, then reserve 4
    assert mesh.check_and_consume("svc", cost=4, now_ns=0)["allowed"] is True
    r1 = mesh.reserve("svc", cost=4, now_ns=0, ttl_ns=10_000)
    assert r1 is not None

    # Commit with partial refund of 2 -> available should become 4
    assert mesh.commit(r1, actual_cost=2, now_ns=0) is True
    assert mesh.snapshot_metrics(0)["svc"]["available_tokens"] == 4
    # Double commit & release after commit MUST return False and NOT refund again
    assert mesh.commit(r1, actual_cost=0, now_ns=0) is False
    assert mesh.release(r1, now_ns=0) is False
    assert mesh.snapshot_metrics(0)["svc"]["available_tokens"] == 4

    # Double release MUST return False and NOT refund twice
    r2 = mesh.reserve("svc", cost=4, now_ns=0, ttl_ns=10_000)
    assert r2 is not None
    assert mesh.release(r2, now_ns=0) is True
    assert mesh.release(r2, now_ns=0) is False
    assert mesh.commit(r2, actual_cost=1, now_ns=0) is False
    assert mesh.snapshot_metrics(0)["svc"]["available_tokens"] == 4

    # Unknown reservation id
    assert mesh.commit("res-nonexistent", actual_cost=0, now_ns=0) is False
    assert mesh.release("res-nonexistent", now_ns=0) is False


def test_19_reservation_with_borrowing_and_partial_refund_metrics():
    mesh = QuotaMesh([
        TenantConfig("parent", None, rate_per_sec=100, burst=30),
        TenantConfig("child", "parent", rate_per_sec=10, burst=5, max_borrow=5),
    ])
    # Exhaust child's own burst
    assert mesh.check_and_consume("child", cost=5, now_ns=0)["allowed"] is True
    # Reserve 4 (borrowing 4 from parent), then commit with actual_cost=1 (refunds 3)
    res_id = mesh.reserve("child", cost=4, now_ns=0, ttl_ns=10_000)
    assert res_id is not None
    assert mesh.commit(res_id, actual_cost=1, now_ns=0) is True
    snap = mesh.snapshot_metrics(0)
    assert snap["child"]["borrowed_total"] == 1
    assert snap["parent"]["available_tokens"] == 24

    # Reserve 3 (borrowing), then release -> adds 0 to borrowed_total and refunds parent
    res2 = mesh.reserve("child", cost=3, now_ns=0, ttl_ns=10_000)
    assert res2 is not None
    assert mesh.release(res2, now_ns=0) is True
    snap2 = mesh.snapshot_metrics(0)
    assert snap2["child"]["borrowed_total"] == 1
    assert snap2["parent"]["available_tokens"] == 24


def test_20_exceeds_burst_returns_minus_one_without_mutating_state():
    mesh = QuotaMesh([
        TenantConfig("root", None, rate_per_sec=10, burst=10),
        TenantConfig("child", "root", rate_per_sec=10, burst=6, max_borrow=2),
    ])
    # Child max possible is 6 + 2 = 8; requesting 9 can never succeed
    r1 = mesh.check_and_consume("child", cost=9, now_ns=0)
    assert r1 == {"allowed": False, "borrowed": 0, "retry_after_ns": -1, "reason": "EXCEEDS_BURST"}
    # Reserve also returns None
    assert mesh.reserve("child", cost=9, now_ns=0, ttl_ns=1000) is None
    # Neither root nor child was mutated
    snap = mesh.snapshot_metrics(0)
    assert snap["child"]["available_tokens"] == 6
    assert snap["root"]["available_tokens"] == 10
    assert snap["child"]["denied"] == 2


def test_21_snapshot_metrics_complete_accounting_and_multiple_roots():
    mesh = QuotaMesh([
        TenantConfig("org_a", None, rate_per_sec=5, burst=10),
        TenantConfig("a_svc", "org_a", rate_per_sec=5, burst=5),
        TenantConfig("org_b", None, rate_per_sec=5, burst=10),
        TenantConfig("b_svc", "org_b", rate_per_sec=5, burst=5),
    ])
    assert mesh.check_and_consume("a_svc", cost=5, now_ns=0)["allowed"] is True
    assert mesh.check_and_consume("a_svc", cost=1, now_ns=0)["allowed"] is False

    # org_b and b_svc are completely unaffected by org_a exhaustion
    snap = mesh.snapshot_metrics(0)
    expected_keys = {
        "allowed", "denied", "shed", "borrowed_total", "active_reservations", "available_tokens"
    }
    for tid in ("org_a", "a_svc", "org_b", "b_svc"):
        assert set(snap[tid].keys()) == expected_keys

    assert snap["a_svc"]["allowed"] == 1
    assert snap["a_svc"]["denied"] == 1
    assert snap["a_svc"]["available_tokens"] == 0
    assert snap["org_a"]["available_tokens"] == 5
    assert snap["org_b"]["available_tokens"] == 10
    assert snap["b_svc"]["available_tokens"] == 5


def test_22_deterministic_500_event_multi_tenant_simulator_conservation_invariant():
    """500-event multi-tenant deterministic simulation checking global token conservation."""
    rng = random.Random(20261201)
    root_rate = 11
    root_burst = 60
    configs = [
        TenantConfig("root", None, rate_per_sec=root_rate, burst=root_burst, priority_floor=2),
        TenantConfig("team_alpha", "root", rate_per_sec=7, burst=30, max_borrow=0, priority_floor=1),
        TenantConfig("team_beta", "root", rate_per_sec=7, burst=30, max_borrow=0, priority_floor=1),
        TenantConfig("svc_a1", "team_alpha", rate_per_sec=3, burst=12, max_borrow=6),
        TenantConfig("svc_a2", "team_alpha", rate_per_sec=5, burst=15, max_borrow=4),
        TenantConfig("svc_b1", "team_beta", rate_per_sec=3, burst=14, max_borrow=5),
    ]
    mesh = QuotaMesh(configs)
    leaf_tenants = ["svc_a1", "svc_a2", "svc_b1"]
    cfg_map = {c.tenant_id: c for c in configs}

    # Oracle tracking committed consumption and active reservations
    total_root_consumed = 0
    # res_id -> (tenant_id, reserved_cost, expires_at_ns)
    active_res: dict[str, tuple[str, int, int]] = {}
    now_ns = 0

    def _prune_oracle_expired(t_ns: int) -> None:
        expired_ids = [rid for rid, (_, _, exp) in active_res.items() if exp <= t_ns]
        for rid in expired_ids:
            del active_res[rid]

    for step in range(500):
        now_ns += rng.randint(10_000_000, 120_000_000)  # 10ms..120ms
        _prune_oracle_expired(now_ns)

        action = rng.choices(
            ["consume", "reserve", "commit", "release"],
            weights=[45, 25, 18, 12],
            k=1,
        )[0]

        if action == "consume":
            tid = rng.choice(leaf_tenants)
            cost = rng.randint(1, 6)
            prio = rng.choice([0, 1, 2, 3])
            res = mesh.check_and_consume(tid, cost=cost, now_ns=now_ns, priority=prio)
            if res["allowed"]:
                total_root_consumed += cost
                assert res["retry_after_ns"] == 0
                assert res["borrowed"] >= 0
            else:
                assert res["reason"] in ("RATE_LIMITED", "PRIORITY_SHED", "EXCEEDS_BURST")
                if res["reason"] != "EXCEEDS_BURST":
                    assert res["retry_after_ns"] > 0

        elif action == "reserve":
            tid = rng.choice(leaf_tenants)
            cost = rng.randint(1, 5)
            ttl = rng.randint(50_000_000, 800_000_000)
            prio = rng.choice([0, 1, 2, 3])
            rid = mesh.reserve(tid, cost=cost, now_ns=now_ns, ttl_ns=ttl, priority=prio)
            if rid is not None:
                active_res[rid] = (tid, cost, now_ns + ttl)

        elif action == "commit" and active_res:
            rid = rng.choice(sorted(active_res))
            tid, r_cost, _ = active_res[rid]
            actual = rng.randint(0, r_cost)
            ok = mesh.commit(rid, actual_cost=actual, now_ns=now_ns)
            assert ok is True
            total_root_consumed += actual
            del active_res[rid]

        elif action == "release" and active_res:
            rid = rng.choice(sorted(active_res))
            ok = mesh.release(rid, now_ns=now_ns)
            assert ok is True
            del active_res[rid]

        # Check invariants every 10 steps and on final step
        if step % 10 == 0 or step == 499:
            snap = mesh.snapshot_metrics(now_ns)
            # 1. Global root conservation invariant:
            #    total committed + active reserved <= root_burst + floor(now_ns * root_rate / 1e9)
            active_reserved_sum = sum(c for _, c, _ in active_res.values())
            max_root_supply = root_burst + (now_ns * root_rate) // NS_PER_SEC
            assert total_root_consumed + active_reserved_sum <= max_root_supply, (
                f"Conservation violated at step {step}: "
                f"{total_root_consumed} + {active_reserved_sum} > {max_root_supply}"
            )
            # 2. Per-tenant bounds & active reservation count matches oracle
            for tid, metrics in snap.items():
                assert 0 <= metrics["available_tokens"] <= cfg_map[tid].burst
                expected_active = sum(1 for t, _, _ in active_res.values() if t == tid)
                assert metrics["active_reservations"] == expected_active
                assert metrics["shed"] <= metrics["denied"]

    # Advance well past all TTLs and refill periods -> full quiescence
    quiesce_ns = now_ns + 100 * NS_PER_SEC
    final_snap = mesh.snapshot_metrics(quiesce_ns)
    assert total_root_consumed > 100
    for tid, metrics in final_snap.items():
        assert metrics["active_reservations"] == 0
        assert metrics["available_tokens"] == cfg_map[tid].burst
