# Production Incident Report: RFC 9002 QUIC Loss Detection & NewReno Congestion Controller (`quic_cc.py`)

## Background

`quic_cc.py` implements a zero-dependency **RFC 9002 QUIC Loss Detection and NewReno Congestion Control** state machine (`SentPacket`, `AckFrame`, `QuicRecovery`).

During packet-level interoperability testing against adversarial WAN conditions (high jitter, delayed ACKs, burst losses, ECN-CE marks, blackhole outages, and pure-ACK traffic), transport engineers observed seven distinct protocol violations that cause spurious retransmissions, congestion window collapse or runaway explosion, negative `bytes_in_flight`, and stalled PTO recovery:

1. **Corrupted RTT estimates under large peer `ack_delay`**: When peers report `ack_delay_ms` larger than `max_ack_delay_ms` or larger than `latest_rtt - min_rtt`, `smoothed_rtt` drops below `min_rtt` (and can even become negative), destabilizing all downstream timers.
2. **Premature spurious packet loss on latency spikes or drops**: When `latest_rtt` and `smoothed_rtt` diverge, packets are declared lost before `9/8 * max(latest_rtt, smoothed_rtt)` has elapsed, triggering unnecessary retransmissions and congestion events.
3. **Catastrophic multi-halving inside a single recovery epoch**: Losing multiple packets from the same flight (or receiving loss notifications for packets sent at or before `congestion_recovery_start_time`) repeatedly halves `cwnd` down to `min_window` instead of entering congestion recovery at most once per RTT epoch.
4. **`bytes_in_flight` underflow from non-in-flight / pure-ACK packets**: Acknowledging or discarding packets with `in_flight=False` (such as pure `ACK` frames) corrupts `bytes_in_flight`, allowing over-sending or driving `bytes_in_flight` negative.
5. **Runaway congestion-avoidance window growth**: Once `cwnd >= ssthresh`, acknowledging packets inflates `cwnd` aggressively (growing by a full `max_datagram_size` per acknowledged packet instead of classic additive increase `max_datagram_size * acked_bytes / cwnd`), causing severe bufferbloat and packet loss oscillation.
6. **Stalled PTO backoff and sticky `pto_count`**: Consecutive Probe Timeout (PTO) expirations fail to apply exponential backoff (`2 ** pto_count`), and receiving a fresh ACK acknowledging new packets fails to reset `pto_count` back to `0`.
7. **Missing Persistent Congestion collapse (RFC 9002 §7.6)**: When consecutive ack-eliciting packets spanning at least the persistent congestion duration (`3 * (smoothed_rtt + max(4 * rttvar, kGranularity) + max_ack_delay_ms)`) after the first RTT sample are lost with no intervening acknowledged packet, the controller fails to collapse `cwnd` to `min_window` (`2 * max_datagram_size`) and never records a persistent congestion event.

---

## Protocol Constants & Public API Contract

Preserve the exact constants, dataclasses, class name, method signatures, and zero-third-party-dependency constraint (Python 3.11+ standard library only) in `quic_cc.py`:

### Module Constants (RFC 9002)
- `kPacketThreshold: int = 3`
- `kTimeThreshold: float = 9.0 / 8.0` (`1.125`)
- `kGranularity: float = 1.0` (milliseconds)
- `kInitialRtt: float = 333.0` (milliseconds)
- `kPersistentCongestionThreshold: int = 3`
- `DEFAULT_MAX_DATAGRAM_SIZE: int = 1200`
- `DEFAULT_INITIAL_WINDOW: int = 10 * 1200` (`12000`)
- `DEFAULT_MIN_WINDOW: int = 2 * 1200` (`2400`)
- `DEFAULT_LOSS_REDUCTION_FACTOR: float = 0.5`
- `DEFAULT_MAX_ACK_DELAY: float = 25.0` (milliseconds)

### Data Structures
```python
@dataclass
class SentPacket:
    packet_number: int
    sent_time_ms: float
    sent_bytes: int
    ack_eliciting: bool = True
    in_flight: bool = True

@dataclass
class AckFrame:
    largest_acked: int
    ack_delay_ms: float = 0.0
    acked_ranges: list[tuple[int, int]] = field(default_factory=list)  # inclusive (lo, hi)
    ecn_ce_count: int = 0
```
- When `acked_ranges` is empty, `AckFrame` acknowledges the single packet `[(largest_acked, largest_acked)]`.

### `QuicRecovery` Class
```python
class QuicRecovery:
    def __init__(
        self,
        max_datagram_size: int = DEFAULT_MAX_DATAGRAM_SIZE,
        initial_window: int | None = None,        # defaults to 10 * max_datagram_size
        min_window: int | None = None,            # defaults to 2 * max_datagram_size
        loss_reduction_factor: float = DEFAULT_LOSS_REDUCTION_FACTOR,
        max_ack_delay_ms: float = DEFAULT_MAX_ACK_DELAY,
        initial_rtt_ms: float = kInitialRtt,
    ) -> None: ...
```

#### Required Read-Only Properties
- `cwnd -> float`: Current congestion window in bytes.
- `ssthresh -> float`: Slow-start threshold in bytes (initially `math.inf`).
- `bytes_in_flight -> int`: Total bytes of tracked packets with `in_flight=True` (must never be negative).
- `smoothed_rtt -> float`: RFC 9002 EWMA smoothed RTT in milliseconds.
- `rttvar -> float`: RFC 9002 RTT variance in milliseconds.
- `min_rtt -> float`: Minimum observed `latest_rtt` in milliseconds (`math.inf` before first RTT sample).
- `latest_rtt -> float`: Most recent `latest_rtt` sample in milliseconds.
- `pto_count -> int`: Consecutive PTO expiration counter (reset to `0` when an ACK acknowledges new packets).
- `in_recovery -> bool`: `True` while in congestion recovery; exits to `False` once an `in_flight` packet sent strictly after `congestion_recovery_start_time_ms` is acknowledged (or upon persistent congestion collapse).
- `persistent_congestion_count -> int`: Total number of RFC 9002 §7.6 persistent congestion collapses triggered.
- `loss_time_ms -> float | None`: Next scheduled time-threshold loss detection deadline, or `None`.
- `in_flight_packet_numbers -> list[int]`: Sorted list of currently unacknowledged `in_flight` packet numbers.

#### Required Methods
- `on_packet_sent(packet_number: int, sent_bytes: int, now_ms: float, *, ack_eliciting: bool = True, in_flight: bool = True) -> SentPacket`
  - Tracks a sent packet. Only packets with `in_flight=True` increment `bytes_in_flight`. Only packets with `in_flight=True` and `ack_eliciting=True` advance `time_of_last_ack_eliciting_packet_ms` and arm the PTO timer.
- `update_rtt(latest_rtt_ms: float, ack_delay_ms: float, now_ms: float) -> None`
  - Implements RFC 9002 §5.3 RTT estimation:
    - First sample sets `min_rtt = latest_rtt_ms`, `smoothed_rtt = latest_rtt_ms`, `rttvar = latest_rtt_ms / 2.0`, and records `first_rtt_sample_ms = now_ms`.
    - Subsequent samples update `min_rtt = min(min_rtt, latest_rtt_ms)`, cap `adjusted_ack_delay = min(max(0.0, ack_delay_ms), max_ack_delay_ms)`, and subtract `adjusted_ack_delay` from `latest_rtt_ms` **only if** `latest_rtt_ms >= min_rtt + adjusted_ack_delay`.
    - Updates `rttvar = 0.75 * rttvar + 0.25 * abs(smoothed_rtt - adjusted_rtt)` and `smoothed_rtt = 0.875 * smoothed_rtt + 0.125 * adjusted_rtt`.
- `on_ack_received(ack: AckFrame, now_ms: float) -> dict[str, Any]`
  - Processes an incoming `AckFrame`, updating `largest_acked_packet`, RTT (when `ack.largest_acked` is newly acknowledged and at least one newly acknowledged packet is `ack_eliciting`), ECN-CE congestion signaling (when `ack.ecn_ce_count` increases above previously seen `ecn_ce_counter`), `bytes_in_flight` (only for `in_flight` packets), PTO counter reset (`pto_count = 0`), loss detection (`detect_lost_packets`), and NewReno `cwnd` growth (slow start vs. congestion avoidance, skipping packets sent at or before `congestion_recovery_start_time_ms`).
  - Duplicate / out-of-order ACKs that acknowledge no new tracked packets must be no-ops and return empty `"newly_acked"` and `"lost"` lists.
  - Returns `{"newly_acked": list[int], "lost": list[int], "congestion_event": bool, "persistent_congestion": bool}`.
- `detect_lost_packets(now_ms: float) -> list[SentPacket]`
  - Implements RFC 9002 §6.1 & §A.10 loss detection:
    - `loss_delay = max(kTimeThreshold * max(latest_rtt, smoothed_rtt), kGranularity)`.
    - A packet with `packet_number <= largest_acked_packet` is lost if `largest_acked_packet >= packet_number + kPacketThreshold` OR `sent_time_ms <= now_ms - loss_delay`.
    - Remaining unacknowledged packets with `packet_number < largest_acked_packet` set `loss_time_ms = min(pkt.sent_time_ms + loss_delay)`.
    - Removes lost packets, decrements `bytes_in_flight` only for `in_flight` lost packets, triggers at most one congestion event per recovery epoch (using the largest lost `in_flight` packet's `sent_time_ms`), and checks RFC 9002 §7.6 persistent congestion across contiguous lost ack-eliciting packets sent at or after `first_rtt_sample_ms` with no intervening acknowledged packet.
- `get_loss_or_pto_timer(now_ms: float) -> tuple[str | None, float | None]`
  - Implements RFC 9002 §A.8:
    - If `loss_time_ms is not None`, returns `("loss", loss_time_ms)`.
    - Else if no ack-eliciting packets are in flight, returns `(None, None)`.
    - Else returns `("pto", time_of_last_ack_eliciting_packet_ms + pto_duration_ms())`, where `pto_duration_ms() = (smoothed_rtt + max(4.0 * rttvar, kGranularity) + max_ack_delay_ms) * (2 ** pto_count)`.
- `on_loss_detection_timeout(now_ms: float) -> dict[str, Any]`
  - Implements RFC 9002 §A.9:
    - If `loss_time_ms is not None`, runs `detect_lost_packets(now_ms)` and returns `{"action": "loss_detection", "lost": [...], "probe_packets": 0, "pto_count": pto_count}`.
    - Otherwise increments `pto_count += 1` (without reducing `cwnd`) and returns `{"action": "pto", "lost": [], "probe_packets": 2 if ack_eliciting_in_flight > 0 else 1, "pto_count": pto_count}`.
- `can_send(size_bytes: int) -> bool`
  - Returns `True` iff `size_bytes <= 0` or `bytes_in_flight + size_bytes <= cwnd`.

---

## Deliverable

Fix all RFC 9002 protocol defects in `quic_cc.py` while keeping zero third-party dependencies so that all 22 automated tests in `tests/test_quic_cc.py` pass completely.
