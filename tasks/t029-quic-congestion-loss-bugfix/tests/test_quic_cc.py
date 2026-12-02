"""Rigorous 22-test suite for RFC 9002 QUIC Loss Detection & NewReno CC (T-029)."""
from __future__ import annotations

import ast
import inspect
import math
import random
import sys
from pathlib import Path

import pytest

import quic_cc
from quic_cc import (
    DEFAULT_INITIAL_WINDOW,
    DEFAULT_LOSS_REDUCTION_FACTOR,
    DEFAULT_MAX_ACK_DELAY,
    DEFAULT_MAX_DATAGRAM_SIZE,
    DEFAULT_MIN_WINDOW,
    AckFrame,
    QuicRecovery,
    SentPacket,
    kGranularity,
    kPacketThreshold,
    kTimeThreshold,
)


def _bootstrap_rtt(ctrl: QuicRecovery, rtt_ms: float = 50.0, t0: float = 0.0) -> None:
    """Send and ACK packet 0 to establish first_rtt_sample_ms and clean RTT baseline."""
    ctrl.on_packet_sent(0, 1200, t0)
    ctrl.on_ack_received(AckFrame(largest_acked=0, ack_delay_ms=0.0, acked_ranges=[(0, 0)]), t0 + rtt_ms)


def test_01_ast_zero_third_party_imports():
    src = Path(inspect.getfile(quic_cc)).read_text(encoding="utf-8")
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


def test_02_initial_state_and_constants():
    assert kPacketThreshold == 3
    assert math.isclose(kTimeThreshold, 9.0 / 8.0, rel_tol=1e-12)
    assert math.isclose(kGranularity, 1.0, rel_tol=1e-12)
    assert DEFAULT_MAX_DATAGRAM_SIZE == 1200
    assert DEFAULT_INITIAL_WINDOW == 12000
    assert DEFAULT_MIN_WINDOW == 2400
    assert math.isclose(DEFAULT_LOSS_REDUCTION_FACTOR, 0.5)
    assert math.isclose(DEFAULT_MAX_ACK_DELAY, 25.0)

    ctrl = QuicRecovery()
    assert ctrl.cwnd == 12000.0
    assert math.isinf(ctrl.ssthresh)
    assert ctrl.bytes_in_flight == 0
    assert ctrl.smoothed_rtt == 333.0
    assert ctrl.rttvar == 166.5
    assert math.isinf(ctrl.min_rtt)
    assert ctrl.pto_count == 0
    assert ctrl.in_recovery is False
    assert ctrl.persistent_congestion_count == 0
    assert ctrl.get_loss_or_pto_timer(0.0) == (None, None)


def test_03_rtt_first_sample_and_ewma_normal_ack_delay():
    ctrl = QuicRecovery(max_ack_delay_ms=25.0)
    ctrl.update_rtt(latest_rtt_ms=100.0, ack_delay_ms=10.0, now_ms=100.0)
    assert ctrl.min_rtt == 100.0
    assert ctrl.smoothed_rtt == 100.0
    assert ctrl.rttvar == 50.0

    # Second sample: latest_rtt=130, ack_delay=15 <= max_ack_delay (25),
    # and 130 >= 100 + 15, so adjusted_rtt = 115.0
    ctrl.update_rtt(latest_rtt_ms=130.0, ack_delay_ms=15.0, now_ms=230.0)
    expected_rttvar = 0.75 * 50.0 + 0.25 * abs(100.0 - 115.0)
    expected_srtt = 0.875 * 100.0 + 0.125 * 115.0
    assert math.isclose(ctrl.min_rtt, 100.0, rel_tol=1e-9)
    assert math.isclose(ctrl.rttvar, expected_rttvar, rel_tol=1e-9)
    assert math.isclose(ctrl.smoothed_rtt, expected_srtt, rel_tol=1e-9)


def test_04_rtt_clamps_ack_delay_above_max_ack_delay():
    ctrl = QuicRecovery(max_ack_delay_ms=25.0)
    ctrl.update_rtt(latest_rtt_ms=60.0, ack_delay_ms=0.0, now_ms=60.0)
    # Peer reports huge ack_delay=150ms, must be clamped to max_ack_delay=25ms
    # latest_rtt=120 >= min_rtt(60) + 25 => adjusted_rtt = 120 - 25 = 95 (NOT 120 - 150 = -30!)
    ctrl.update_rtt(latest_rtt_ms=120.0, ack_delay_ms=150.0, now_ms=180.0)
    expected_srtt = 0.875 * 60.0 + 0.125 * 95.0
    expected_rttvar = 0.75 * 30.0 + 0.25 * abs(60.0 - 95.0)
    assert math.isclose(ctrl.smoothed_rtt, expected_srtt, rel_tol=1e-9)
    assert math.isclose(ctrl.rttvar, expected_rttvar, rel_tol=1e-9)


def test_05_rtt_does_not_subtract_ack_delay_below_min_rtt():
    ctrl = QuicRecovery(max_ack_delay_ms=25.0)
    ctrl.update_rtt(latest_rtt_ms=50.0, ack_delay_ms=0.0, now_ms=50.0)
    # latest_rtt=58, ack_delay=20 => 58 < 50 + 20, so RFC 9002 §5.3 forbids subtracting ack_delay!
    # adjusted_rtt must stay 58.0 (NOT 38.0).
    ctrl.update_rtt(latest_rtt_ms=58.0, ack_delay_ms=20.0, now_ms=110.0)
    expected_srtt = 0.875 * 50.0 + 0.125 * 58.0
    expected_rttvar = 0.75 * 25.0 + 0.25 * abs(50.0 - 58.0)
    assert ctrl.smoothed_rtt >= ctrl.min_rtt
    assert math.isclose(ctrl.smoothed_rtt, expected_srtt, rel_tol=1e-9)
    assert math.isclose(ctrl.rttvar, expected_rttvar, rel_tol=1e-9)


def test_06_loss_detection_packet_threshold_exact_3():
    ctrl = QuicRecovery()
    _bootstrap_rtt(ctrl, rtt_ms=100.0, t0=0.0)
    # Send pkts 1, 2, 3, 4 closely spaced (1ms apart)
    for pn, t in [(1, 100.0), (2, 101.0), (3, 102.0), (4, 103.0)]:
        ctrl.on_packet_sent(pn, 1200, t)

    # ACK pkt 3 at t=150ms (diff = 3 - 1 = 2 < 3, time = 50ms < 112.5ms) -> pkt 1 NOT lost yet
    res1 = ctrl.on_ack_received(AckFrame(largest_acked=3, acked_ranges=[(3, 3)]), 150.0)
    assert res1["lost"] == []
    assert 1 in ctrl.in_flight_packet_numbers
    assert 2 in ctrl.in_flight_packet_numbers

    # ACK pkt 4 at t=151ms (diff = 4 - 1 = 3 >= kPacketThreshold) -> pkt 1 lost, pkt 2 still tracked
    res2 = ctrl.on_ack_received(AckFrame(largest_acked=4, acked_ranges=[(4, 4)]), 151.0)
    assert res2["lost"] == [1]
    assert 2 in ctrl.in_flight_packet_numbers


def test_07_loss_detection_time_threshold_uses_max_of_latest_and_smoothed_rtt():
    ctrl = QuicRecovery()
    # Establish smoothed_rtt = 100.0
    _bootstrap_rtt(ctrl, rtt_ms=100.0, t0=0.0)
    # Send pkt 1 at t=200, pkt 2 at t=260
    ctrl.on_packet_sent(1, 1200, 200.0)
    ctrl.on_packet_sent(2, 1200, 260.0)
    # ACK pkt 2 at t=280 -> latest_rtt = 20.0, smoothed_rtt = 0.875*100 + 0.125*20 = 90.0.
    # RFC 9002 loss_delay = 9/8 * max(20.0, 90.0) = 101.25ms.
    # Elapsed for pkt 1 is 280 - 200 = 80ms < 101.25ms -> MUST NOT be declared lost!
    # (Buggy min(20, 90) would give loss_delay=22.5ms and falsely declare pkt 1 lost!)
    res = ctrl.on_ack_received(AckFrame(largest_acked=2, acked_ranges=[(2, 2)]), 280.0)
    assert res["lost"] == []
    assert 1 in ctrl.in_flight_packet_numbers
    assert ctrl.loss_time_ms is not None
    assert math.isclose(ctrl.loss_time_ms, 200.0 + 1.125 * 90.0, rel_tol=1e-9)

    # Now test the reverse: small smoothed_rtt (40ms), sudden large latest_rtt (120ms)
    ctrl2 = QuicRecovery()
    _bootstrap_rtt(ctrl2, rtt_ms=40.0, t0=0.0)
    ctrl2.on_packet_sent(1, 1200, 100.0)
    ctrl2.on_packet_sent(2, 1200, 100.0)
    # ACK pkt 2 at t=220 -> latest_rtt = 120.0, smoothed_rtt = 50.0
    # loss_delay = 9/8 * max(120, 50) = 135.0ms -> elapsed 120ms < 135ms -> pkt 1 NOT lost!
    res2 = ctrl2.on_ack_received(AckFrame(largest_acked=2, acked_ranges=[(2, 2)]), 220.0)
    assert res2["lost"] == []
    assert math.isclose(ctrl2.loss_time_ms or 0.0, 100.0 + 135.0, rel_tol=1e-9)


def test_08_loss_detection_time_threshold_granularity_floor():
    ctrl = QuicRecovery()
    _bootstrap_rtt(ctrl, rtt_ms=0.2, t0=0.0)
    ctrl.on_packet_sent(1, 1200, 10.0)
    ctrl.on_packet_sent(2, 1200, 10.1)
    # ACK pkt 2 at 10.3ms -> latest_rtt = 0.2ms, 9/8 * 0.2 = 0.225 < kGranularity (1.0ms)
    res = ctrl.on_ack_received(AckFrame(largest_acked=2, acked_ranges=[(2, 2)]), 10.3)
    assert res["lost"] == []
    assert math.isclose(ctrl.loss_time_ms or 0.0, 10.0 + kGranularity, rel_tol=1e-9)

    # At t = 11.0ms, loss timer expires and detects pkt 1 lost
    out = ctrl.on_loss_detection_timeout(11.0)
    assert out["action"] == "loss_detection"
    assert out["lost"] == [1]


def test_09_single_halving_within_same_recovery_epoch_burst_loss():
    ctrl = QuicRecovery()
    _bootstrap_rtt(ctrl, rtt_ms=50.0, t0=0.0)
    # cwnd after bootstrap is 12000 + 1200 = 13200
    assert ctrl.cwnd == 13200.0

    # Send 6 packets in one flight (pkts 1..6) at t=50..55ms
    for pn in range(1, 7):
        ctrl.on_packet_sent(pn, 1200, 50.0 + pn)

    # Pkts 1, 2, 3 are all lost when pkt 6 is ACKed at t=110ms
    res = ctrl.on_ack_received(AckFrame(largest_acked=6, acked_ranges=[(6, 6)]), 110.0)
    assert res["lost"] == [1, 2, 3]
    assert res["congestion_event"] is True
    assert ctrl.in_recovery is True
    # MUST halve cwnd ONCE: 13200 * 0.5 = 6600.0 (NOT 3300 or 2400!)
    assert math.isclose(ctrl.cwnd, 6600.0, rel_tol=1e-9)
    assert math.isclose(ctrl.ssthresh, 6600.0, rel_tol=1e-9)


def test_10_recovery_epoch_blocks_late_loss_and_allows_next_epoch():
    ctrl = QuicRecovery()
    _bootstrap_rtt(ctrl, rtt_ms=50.0, t0=0.0)
    for pn in range(1, 6):
        ctrl.on_packet_sent(pn, 1200, 50.0 + pn)

    # ACK pkt 4 at t=105 -> loses pkt 1 -> enters recovery at t=105, cwnd = 13200 * 0.5 = 6600
    ctrl.on_ack_received(AckFrame(largest_acked=4, acked_ranges=[(4, 4)]), 105.0)
    assert math.isclose(ctrl.cwnd, 6600.0, rel_tol=1e-9)
    assert ctrl.in_recovery is True

    # ACK pkt 5 at t=110 -> loses pkt 2 (sent at 52.0 <= recovery_start 105.0) -> MUST NOT halve again!
    ctrl.on_ack_received(AckFrame(largest_acked=5, acked_ranges=[(5, 5)]), 110.0)
    assert math.isclose(ctrl.cwnd, 6600.0, rel_tol=1e-9)

    # Now send new packets AFTER recovery_start (t=105): pkts 6..9 at t=120..123
    for pn in range(6, 10):
        ctrl.on_packet_sent(pn, 1200, 120.0 + (pn - 6))
    # ACK pkt 6 at t=170 -> exits recovery (sent_time 120 > 105), grows slightly in CA
    ctrl.on_ack_received(AckFrame(largest_acked=6, acked_ranges=[(6, 6)]), 170.0)
    assert ctrl.in_recovery is False
    cwnd_before_second_loss = ctrl.cwnd

    # ACK pkt 9 at t=175 -> loses pkt 6? No, pkt 6 acked. Send pkt 10 at 176, ACK pkt 10 -> loses pkt 7 (sent 121 > 105)!
    ctrl.on_packet_sent(10, 1200, 176.0)
    res = ctrl.on_ack_received(AckFrame(largest_acked=10, acked_ranges=[(10, 10)]), 226.0)
    assert 7 in res["lost"]
    assert res["congestion_event"] is True
    assert ctrl.in_recovery is True
    assert math.isclose(ctrl.cwnd, max(cwnd_before_second_loss * 0.5, 2400.0), rel_tol=1e-9)


def test_11_non_inflight_pure_ack_packets_do_not_affect_bytes_in_flight():
    ctrl = QuicRecovery()
    ctrl.on_packet_sent(0, 1200, 0.0, ack_eliciting=True, in_flight=True)
    # Pure ACK packets are NOT in_flight and NOT ack_eliciting
    ctrl.on_packet_sent(1, 48, 5.0, ack_eliciting=False, in_flight=False)
    ctrl.on_packet_sent(2, 64, 10.0, ack_eliciting=False, in_flight=False)
    assert ctrl.bytes_in_flight == 1200

    # ACK all three packets (including pure ACKs)
    ctrl.on_ack_received(AckFrame(largest_acked=2, acked_ranges=[(0, 2)]), 50.0)
    assert ctrl.bytes_in_flight == 0

    # Also test a pure ACK packet being declared lost: must not decrement bytes_in_flight
    ctrl.on_packet_sent(3, 50, 60.0, ack_eliciting=False, in_flight=False)
    ctrl.on_packet_sent(4, 1200, 61.0, ack_eliciting=True, in_flight=True)
    ctrl.on_packet_sent(5, 1200, 62.0, ack_eliciting=True, in_flight=True)
    ctrl.on_packet_sent(6, 1200, 63.0, ack_eliciting=True, in_flight=True)
    assert ctrl.bytes_in_flight == 3600

    # ACK pkt 6 -> pkt 3 (non-in-flight) is declared lost; must NOT trigger congestion or touch bytes_in_flight
    cwnd_before = ctrl.cwnd
    res = ctrl.on_ack_received(AckFrame(largest_acked=6, acked_ranges=[(6, 6)]), 113.0)
    assert 3 in res["lost"]
    assert ctrl.bytes_in_flight == 2400
    assert ctrl.in_recovery is False
    assert ctrl.cwnd > cwnd_before


def test_12_slow_start_exponential_cwnd_growth_and_can_send():
    ctrl = QuicRecovery(max_datagram_size=1200, initial_window=4800)
    assert ctrl.can_send(4800) is True
    assert ctrl.can_send(4801) is False

    for pn in range(4):
        ctrl.on_packet_sent(pn, 1200, float(pn))
    assert ctrl.bytes_in_flight == 4800
    assert ctrl.can_send(1) is False
    assert ctrl.can_send(0) is True

    ctrl.on_ack_received(AckFrame(largest_acked=3, acked_ranges=[(0, 3)]), 40.0)
    assert ctrl.bytes_in_flight == 0
    # In slow start, cwnd doubled from 4800 -> 9600
    assert math.isclose(ctrl.cwnd, 9600.0, rel_tol=1e-9)
    assert ctrl.can_send(9600) is True


def test_13_congestion_avoidance_linear_growth_per_rtt():
    ctrl = QuicRecovery(max_datagram_size=1200, initial_window=12000)
    _bootstrap_rtt(ctrl, rtt_ms=40.0, t0=0.0)
    # Trigger a single congestion event so cwnd == ssthresh == 6600.0
    for pn in range(1, 5):
        ctrl.on_packet_sent(pn, 1200, 40.0 + pn)
    ctrl.on_ack_received(AckFrame(largest_acked=4, acked_ranges=[(4, 4)]), 90.0)
    assert math.isclose(ctrl.cwnd, 6600.0, rel_tol=1e-9)
    assert math.isclose(ctrl.ssthresh, 6600.0, rel_tol=1e-9)

    # Send 5 packets AFTER recovery_start (t=90) and ACK them one by one
    expected_cwnd = 6600.0
    for idx in range(5):
        pn = 10 + idx
        sent_t = 100.0 + idx
        ctrl.on_packet_sent(pn, 1200, sent_t)
        ctrl.on_ack_received(AckFrame(largest_acked=pn, acked_ranges=[(pn, pn)]), sent_t + 40.0)
        expected_cwnd += 1200.0 * 1200.0 / expected_cwnd

    assert ctrl.in_recovery is False
    # Exact RFC 9002 additive increase (~7623.9 bytes, NOT 12600!)
    assert math.isclose(ctrl.cwnd, expected_cwnd, rel_tol=1e-9)
    assert ctrl.cwnd < 8000.0


def test_14_packets_sent_during_recovery_do_not_grow_cwnd():
    ctrl = QuicRecovery()
    _bootstrap_rtt(ctrl, rtt_ms=50.0, t0=0.0)
    # Send pkts 1..6 at t=50..55
    for pn in range(1, 7):
        ctrl.on_packet_sent(pn, 1200, 50.0 + pn)
    # ACK pkt 4 at t=105 -> loses pkt 1, recovery starts at 105, cwnd = 6600
    ctrl.on_ack_received(AckFrame(largest_acked=4, acked_ranges=[(4, 4)]), 105.0)
    assert math.isclose(ctrl.cwnd, 6600.0)

    # ACK pkt 5 and pkt 6 (both sent at 55, 56 <= 105) -> MUST NOT grow cwnd or exit recovery
    ctrl.on_ack_received(AckFrame(largest_acked=6, acked_ranges=[(5, 6)]), 112.0)
    assert math.isclose(ctrl.cwnd, 6600.0)
    assert ctrl.in_recovery is True

    # Send pkt 7 at t=115 (> 105) and ACK -> exits recovery and grows in CA
    ctrl.on_packet_sent(7, 1200, 115.0)
    ctrl.on_ack_received(AckFrame(largest_acked=7, acked_ranges=[(7, 7)]), 165.0)
    assert ctrl.in_recovery is False
    assert math.isclose(ctrl.cwnd, 6600.0 + 1200.0 * 1200.0 / 6600.0, rel_tol=1e-9)


def test_15_ecn_ce_triggers_congestion_once_per_epoch():
    ctrl = QuicRecovery()
    _bootstrap_rtt(ctrl, rtt_ms=40.0, t0=0.0)
    ctrl.on_packet_sent(1, 1200, 50.0)
    ctrl.on_packet_sent(2, 1200, 52.0)
    # First ECN-CE mark on pkt 1 at t=90 -> halves cwnd (13200 -> 6600)
    res1 = ctrl.on_ack_received(
        AckFrame(largest_acked=1, acked_ranges=[(1, 1)], ecn_ce_count=1), 90.0
    )
    assert res1["congestion_event"] is True
    assert ctrl.in_recovery is True
    assert math.isclose(ctrl.cwnd, 6600.0, rel_tol=1e-9)

    # Second ECN-CE increase on pkt 2 (sent at 52.0 <= recovery_start 90.0) -> SAME epoch, NO second halving!
    res2 = ctrl.on_ack_received(
        AckFrame(largest_acked=2, acked_ranges=[(2, 2)], ecn_ce_count=2), 95.0
    )
    assert res2["congestion_event"] is False
    assert math.isclose(ctrl.cwnd, 6600.0, rel_tol=1e-9)


def test_16_pto_exponential_backoff_and_no_cwnd_reduction():
    ctrl = QuicRecovery(max_ack_delay_ms=25.0)
    _bootstrap_rtt(ctrl, rtt_ms=60.0, t0=0.0)
    # After bootstrap: smoothed_rtt=60, rttvar=30 => base_pto = 60 + 4*30 + 25 = 205ms
    base_pto = 60.0 + 4.0 * 30.0 + 25.0
    cwnd_before = ctrl.cwnd

    ctrl.on_packet_sent(1, 1200, 100.0)
    kind0, t0 = ctrl.get_loss_or_pto_timer(100.0)
    assert kind0 == "pto"
    assert math.isclose(t0 or 0.0, 100.0 + base_pto, rel_tol=1e-9)

    # Fire 3 consecutive PTOs and verify 1x -> 2x -> 4x -> 8x exponential backoff
    for expected_count in (1, 2, 3):
        ev = ctrl.on_loss_detection_timeout(100.0 + base_pto * (2 ** (expected_count - 1)))
        assert ev["action"] == "pto"
        assert ev["probe_packets"] == 2
        assert ev["pto_count"] == expected_count
        assert ctrl.pto_count == expected_count
        assert ctrl.cwnd == cwnd_before
        kind_n, deadline_n = ctrl.get_loss_or_pto_timer(200.0)
        assert kind_n == "pto"
        assert math.isclose(
            deadline_n or 0.0,
            100.0 + base_pto * (2 ** expected_count),
            rel_tol=1e-9,
        )


def test_17_pto_count_resets_on_fresh_ack_not_on_duplicate_ack():
    ctrl = QuicRecovery(max_ack_delay_ms=25.0)
    _bootstrap_rtt(ctrl, rtt_ms=50.0, t0=0.0)
    ctrl.on_packet_sent(1, 1200, 100.0)
    ctrl.on_packet_sent(2, 1200, 110.0)

    ctrl.on_loss_detection_timeout(300.0)
    ctrl.on_loss_detection_timeout(700.0)
    assert ctrl.pto_count == 2

    # Duplicate ACK for already-acked pkt 0 MUST NOT reset pto_count
    ctrl.on_ack_received(AckFrame(largest_acked=0, acked_ranges=[(0, 0)]), 710.0)
    assert ctrl.pto_count == 2

    # Fresh ACK for pkt 1 MUST reset pto_count to 0 and restore 1x PTO duration
    ctrl.on_ack_received(AckFrame(largest_acked=1, acked_ranges=[(1, 1)]), 720.0)
    assert ctrl.pto_count == 0
    base_pto = ctrl.smoothed_rtt + max(4.0 * ctrl.rttvar, kGranularity) + ctrl.max_ack_delay_ms
    assert math.isclose(ctrl.pto_duration_ms(), base_pto, rel_tol=1e-9)


def test_18_loss_timer_takes_precedence_over_pto_timer_and_fires():
    ctrl = QuicRecovery()
    _bootstrap_rtt(ctrl, rtt_ms=80.0, t0=0.0)
    ctrl.on_packet_sent(1, 1200, 100.0)
    ctrl.on_packet_sent(2, 1200, 110.0)
    # ACK pkt 2 at t=190 -> pkt 1 is within packet threshold (2-1 < 3) and elapsed 90ms == loss_delay(90ms)?
    # Wait: latest_rtt=80, srtt=80 -> loss_delay = 90.0ms. At t=185 (latest_rtt=75, srtt=79.375),
    # loss_delay = 1.125 * 79.375 = 89.296875 -> elapsed 85 < 89.296875 -> loss timer armed!
    ctrl.on_ack_received(AckFrame(largest_acked=2, acked_ranges=[(2, 2)]), 185.0)
    kind, deadline = ctrl.get_loss_or_pto_timer(185.0)
    assert kind == "loss"
    assert deadline is not None and deadline > 185.0

    # Firing the loss timer declares pkt 1 lost and disarms timer (no remaining packets)
    ev = ctrl.on_loss_detection_timeout(deadline)
    assert ev["action"] == "loss_detection"
    assert ev["lost"] == [1]
    assert ctrl.bytes_in_flight == 0
    assert ctrl.get_loss_or_pto_timer(deadline) == (None, None)


def test_19_persistent_congestion_collapses_cwnd_to_min_window():
    ctrl = QuicRecovery(max_datagram_size=1200, initial_window=24000, max_ack_delay_ms=25.0)
    # First RTT sample at t=50ms -> srtt=50, rttvar=25, max_ack_delay=25
    # base_pto = 50 + 100 + 25 = 175ms; pc_duration = 3 * 175 = 525ms
    _bootstrap_rtt(ctrl, rtt_ms=50.0, t0=0.0)
    assert ctrl.cwnd == 25200.0

    # Send contiguous ack-eliciting packets spanning 700ms (> 525ms) AFTER first_rtt_sample_ms=50
    ctrl.on_packet_sent(1, 1200, 100.0)
    ctrl.on_packet_sent(2, 1200, 450.0)
    ctrl.on_packet_sent(3, 1200, 800.0)
    # Send pkt 4 at 860ms and ACK ONLY pkt 4 at 910ms -> pkts 1, 2, 3 are all lost
    ctrl.on_packet_sent(4, 1200, 860.0)
    res = ctrl.on_ack_received(AckFrame(largest_acked=4, acked_ranges=[(4, 4)]), 910.0)

    assert res["lost"] == [1, 2, 3]
    assert res["persistent_congestion"] is True
    assert ctrl.persistent_congestion_count == 1
    # RFC 9002 §7.6: cwnd collapses directly to min_window = 2 * 1200 = 2400.0 (NOT 12600.0!)
    assert math.isclose(ctrl.cwnd, 2400.0, rel_tol=1e-9)
    assert ctrl.bytes_in_flight == 0


def test_20_persistent_congestion_not_triggered_when_intervening_ack_or_short_span():
    # Case A: span shorter than pc_duration -> regular recovery halving only
    ctrl_a = QuicRecovery(max_datagram_size=1200, initial_window=24000, max_ack_delay_ms=25.0)
    _bootstrap_rtt(ctrl_a, rtt_ms=50.0, t0=0.0)
    ctrl_a.on_packet_sent(1, 1200, 100.0)
    ctrl_a.on_packet_sent(2, 1200, 200.0)
    ctrl_a.on_packet_sent(3, 1200, 300.0)
    ctrl_a.on_packet_sent(4, 1200, 350.0)
    res_a = ctrl_a.on_ack_received(AckFrame(largest_acked=4, acked_ranges=[(4, 4)]), 400.0)
    assert res_a["lost"] == [1, 2, 3]
    assert res_a["persistent_congestion"] is False
    assert ctrl_a.persistent_congestion_count == 0
    assert math.isclose(ctrl_a.cwnd, 12600.0, rel_tol=1e-9)

    # Case B: lost pkts 1 (100ms) and 3 (900ms) span 800ms >= pc_duration,
    # BUT intervening pkt 2 (450ms) WAS acknowledged -> breaks persistent congestion!
    ctrl_b = QuicRecovery(max_datagram_size=1200, initial_window=24000, max_ack_delay_ms=25.0)
    _bootstrap_rtt(ctrl_b, rtt_ms=50.0, t0=0.0)
    ctrl_b.on_packet_sent(1, 1200, 100.0)
    ctrl_b.on_packet_sent(2, 1200, 450.0)
    ctrl_b.on_packet_sent(3, 1200, 900.0)
    ctrl_b.on_packet_sent(4, 1200, 960.0)
    # ACK pkt 2 and pkt 4 (so pkt 2 sits between lost pkt 1 and lost pkt 3)
    res_b = ctrl_b.on_ack_received(
        AckFrame(largest_acked=4, acked_ranges=[(2, 2), (4, 4)]), 1010.0
    )
    assert res_b["lost"] == [1, 3]
    assert res_b["persistent_congestion"] is False
    assert ctrl_b.persistent_congestion_count == 0
    assert math.isclose(ctrl_b.cwnd, 12600.0, rel_tol=1e-9)


def test_21_out_of_order_and_duplicate_acks_idempotent():
    ctrl = QuicRecovery()
    _bootstrap_rtt(ctrl, rtt_ms=40.0, t0=0.0)
    for pn in range(1, 5):
        ctrl.on_packet_sent(pn, 1000, 50.0 + pn)

    # Out-of-order ACK for pkt 2 then pkt 1, followed by duplicate overlapping ACK (1, 2)
    r1 = ctrl.on_ack_received(AckFrame(largest_acked=2, acked_ranges=[(2, 2)]), 92.0)
    assert r1["newly_acked"] == [2]
    assert ctrl.bytes_in_flight == 3000

    r2 = ctrl.on_ack_received(AckFrame(largest_acked=2, acked_ranges=[(1, 2)]), 95.0)
    assert r2["newly_acked"] == [1]
    assert ctrl.bytes_in_flight == 2000

    snap_before_dup = ctrl.snapshot_state()
    r3 = ctrl.on_ack_received(AckFrame(largest_acked=2, acked_ranges=[(1, 2)]), 100.0)
    assert r3 == {"newly_acked": [], "lost": [], "congestion_event": False, "persistent_congestion": False}
    assert ctrl.snapshot_state() == snap_before_dup


def test_22_deterministic_multi_step_network_link_simulator():
    """150-packet deterministic WAN simulator verifying invariants & zero leaked packets."""
    rng = random.Random(20261201)
    ctrl = QuicRecovery(max_datagram_size=1200, max_ack_delay_ms=25.0)

    # Pending ACKs scheduled for delivery: list of (deliver_time_ms, AckFrame)
    pending_acks: list[tuple[float, AckFrame]] = []
    received_on_peer: set[int] = set()
    peer_ecn_ce: int = 0
    next_pn = 0
    now_ms = 0.0

    def _build_ranges(pns: set[int]) -> list[tuple[int, int]]:
        ordered = sorted(pns)
        ranges: list[tuple[int, int]] = []
        for pn in ordered:
            if not ranges or pn > ranges[-1][1] + 1:
                ranges.append((pn, pn))
            else:
                ranges[-1] = (ranges[-1][0], pn)
        return ranges

    def _assert_invariants() -> None:
        assert ctrl.bytes_in_flight >= 0
        expected_bif = sum(
            p.sent_bytes for p in ctrl._sent_packets.values() if p.in_flight
        )
        assert ctrl.bytes_in_flight == expected_bif
        assert ctrl.cwnd >= ctrl.min_window
        assert ctrl.smoothed_rtt > 0.0 and math.isfinite(ctrl.smoothed_rtt)
        assert ctrl.rttvar >= 0.0 and math.isfinite(ctrl.rttvar)
        assert ctrl.pto_count >= 0

    for step in range(150):
        now_ms += rng.uniform(5.0, 25.0)

        # Deliver all ACKs due by now_ms
        due = [item for item in pending_acks if item[0] <= now_ms]
        pending_acks = [item for item in pending_acks if item[0] > now_ms]
        due.sort(key=lambda item: item[0])
        for deliver_t, frame in due:
            ctrl.on_ack_received(frame, deliver_t)
            _assert_invariants()

        # Check loss / PTO timer expiration
        kind, deadline = ctrl.get_loss_or_pto_timer(now_ms)
        if kind is not None and deadline is not None and now_ms >= deadline:
            ev = ctrl.on_loss_detection_timeout(now_ms)
            _assert_invariants()
            if ev["action"] == "pto":
                # Transmit a probe packet
                pn = next_pn
                next_pn += 1
                ctrl.on_packet_sent(pn, 1200, now_ms, ack_eliciting=True, in_flight=True)
                received_on_peer.add(pn)
                ack_delay = rng.uniform(0.0, 40.0)
                rtt = rng.uniform(35.0, 75.0)
                frame = AckFrame(
                    largest_acked=max(received_on_peer),
                    ack_delay_ms=ack_delay,
                    acked_ranges=_build_ranges(received_on_peer),
                    ecn_ce_count=peer_ecn_ce,
                )
                pending_acks.append((now_ms + rtt + ack_delay, frame))
                _assert_invariants()

        # Periodically send pure-ACK (non-in-flight) frames
        if step % 7 == 0:
            pn = next_pn
            next_pn += 1
            ctrl.on_packet_sent(pn, 48, now_ms, ack_eliciting=False, in_flight=False)
            if rng.random() > 0.2:
                received_on_peer.add(pn)
            _assert_invariants()

        # Transmit data packet if cwnd permits
        if ctrl.can_send(1200):
            pn = next_pn
            next_pn += 1
            ctrl.on_packet_sent(pn, 1200, now_ms, ack_eliciting=True, in_flight=True)

            # Simulate brief blackout around steps 80..86 and 15% random loss otherwise
            in_blackout = 80 <= step <= 86
            dropped = in_blackout or (rng.random() < 0.15)
            if not dropped:
                received_on_peer.add(pn)
                if rng.random() < 0.06:
                    peer_ecn_ce += 1
                ack_delay = rng.uniform(0.0, 60.0)
                rtt = rng.uniform(30.0, 90.0)
                frame = AckFrame(
                    largest_acked=max(received_on_peer),
                    ack_delay_ms=ack_delay,
                    acked_ranges=_build_ranges(received_on_peer),
                    ecn_ce_count=peer_ecn_ce,
                )
                pending_acks.append((now_ms + rtt + ack_delay, frame))
            _assert_invariants()

    # Drain all pending ACKs and resolve any remaining in-flight packets via final ACK + loss timer
    pending_acks.sort(key=lambda item: item[0])
    for deliver_t, frame in pending_acks:
        now_ms = max(now_ms, deliver_t)
        ctrl.on_ack_received(frame, now_ms)
        _assert_invariants()

    # Send one final sentinel packet, ACK it, and advance past loss timer to drain all remaining
    final_pn = next_pn
    ctrl.on_packet_sent(final_pn, 1200, now_ms + 10.0)
    received_on_peer.add(final_pn)
    now_ms += 5000.0
    ctrl.on_ack_received(
        AckFrame(
            largest_acked=final_pn,
            ack_delay_ms=0.0,
            acked_ranges=_build_ranges(received_on_peer),
            ecn_ce_count=peer_ecn_ce,
        ),
        now_ms,
    )
    _assert_invariants()

    # Every single packet must now be either acknowledged or declared lost -> zero leaks
    assert ctrl.bytes_in_flight == 0
    assert ctrl.in_flight_packet_numbers == []
    assert ctrl.snapshot_state()["tracked_packets"] == 0
    assert ctrl.snapshot_state()["total_acked_packets"] > 50
    assert ctrl.snapshot_state()["total_lost_packets"] > 5
