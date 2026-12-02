"""RFC 9002 QUIC Loss Detection & NewReno Congestion Controller.

Zero-dependency implementation covering RTT estimation, packet/time-threshold
loss detection, Probe Timeout (PTO) scheduling, ECN-CE signaling, NewReno
congestion control, and persistent congestion recovery.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

kPacketThreshold: int = 3
kTimeThreshold: float = 9.0 / 8.0
kGranularity: float = 1.0
kInitialRtt: float = 333.0
kPersistentCongestionThreshold: int = 3

DEFAULT_MAX_DATAGRAM_SIZE: int = 1200
DEFAULT_INITIAL_WINDOW: int = 10 * DEFAULT_MAX_DATAGRAM_SIZE
DEFAULT_MIN_WINDOW: int = 2 * DEFAULT_MAX_DATAGRAM_SIZE
DEFAULT_LOSS_REDUCTION_FACTOR: float = 0.5
DEFAULT_MAX_ACK_DELAY: float = 25.0


@dataclass
class SentPacket:
    """Metadata tracked for a single transmitted QUIC packet."""

    packet_number: int
    sent_time_ms: float
    sent_bytes: int
    ack_eliciting: bool = True
    in_flight: bool = True

    def __post_init__(self) -> None:
        if self.packet_number < 0:
            raise ValueError(f"packet_number must be >= 0, got {self.packet_number}")
        if self.sent_bytes < 0:
            raise ValueError(f"sent_bytes must be >= 0, got {self.sent_bytes}")
        if self.sent_time_ms < 0.0 or not math.isfinite(self.sent_time_ms):
            raise ValueError(f"sent_time_ms must be finite and >= 0, got {self.sent_time_ms}")


@dataclass
class AckFrame:
    """Decoded QUIC ACK frame carrying inclusive packet ranges and ECN counts."""

    largest_acked: int
    ack_delay_ms: float = 0.0
    acked_ranges: list[tuple[int, int]] = field(default_factory=list)
    ecn_ce_count: int = 0

    def __post_init__(self) -> None:
        if self.largest_acked < 0:
            raise ValueError(f"largest_acked must be >= 0, got {self.largest_acked}")
        if self.ack_delay_ms < 0.0 or not math.isfinite(ack_delay := float(self.ack_delay_ms)):
            raise ValueError(f"ack_delay_ms must be finite and >= 0, got {self.ack_delay_ms}")
        self.ack_delay_ms = ack_delay
        if self.ecn_ce_count < 0:
            raise ValueError(f"ecn_ce_count must be >= 0, got {self.ecn_ce_count}")

    def normalized_ranges(self) -> list[tuple[int, int]]:
        """Return sorted inclusive (lo, hi) ACK ranges."""
        if not self.acked_ranges:
            return [(self.largest_acked, self.largest_acked)]
        cleaned: list[tuple[int, int]] = []
        for lo, hi in self.acked_ranges:
            if lo < 0 or hi < lo or hi > self.largest_acked:
                raise ValueError(
                    f"Invalid ACK range ({lo}, {hi}) for largest_acked={self.largest_acked}"
                )
            cleaned.append((lo, hi))
        cleaned.sort()
        return cleaned


class QuicRecovery:
    """QUIC loss detection and NewReno congestion controller (RFC 9002)."""

    def __init__(
        self,
        max_datagram_size: int = DEFAULT_MAX_DATAGRAM_SIZE,
        initial_window: int | None = None,
        min_window: int | None = None,
        loss_reduction_factor: float = DEFAULT_LOSS_REDUCTION_FACTOR,
        max_ack_delay_ms: float = DEFAULT_MAX_ACK_DELAY,
        initial_rtt_ms: float = kInitialRtt,
    ) -> None:
        if max_datagram_size <= 0:
            raise ValueError("max_datagram_size must be positive")
        if not (0.0 < loss_reduction_factor < 1.0):
            raise ValueError("loss_reduction_factor must be in (0, 1)")
        if max_ack_delay_ms < 0.0 or not math.isfinite(max_ack_delay_ms):
            raise ValueError("max_ack_delay_ms must be finite and >= 0")
        if initial_rtt_ms <= 0.0 or not math.isfinite(initial_rtt_ms):
            raise ValueError("initial_rtt_ms must be finite and > 0")

        self.max_datagram_size: int = int(max_datagram_size)
        self.min_window: int = int(
            2 * self.max_datagram_size if min_window is None else min_window
        )
        self.initial_window: int = int(
            10 * self.max_datagram_size if initial_window is None else initial_window
        )
        if self.min_window <= 0 or self.initial_window < self.min_window:
            raise ValueError("initial_window must be >= min_window > 0")

        self.loss_reduction_factor: float = float(loss_reduction_factor)
        self.max_ack_delay_ms: float = float(max_ack_delay_ms)
        self.initial_rtt_ms: float = float(initial_rtt_ms)

        self._cwnd: float = float(self.initial_window)
        self._ssthresh: float = math.inf
        self._bytes_in_flight: int = 0
        self._ack_eliciting_in_flight: int = 0

        self._smoothed_rtt: float = self.initial_rtt_ms
        self._rttvar: float = self.initial_rtt_ms / 2.0
        self._min_rtt: float = math.inf
        self._latest_rtt: float = 0.0
        self._first_rtt_sample_ms: float | None = None

        self._largest_acked_packet: int | None = None
        self._time_of_last_ack_eliciting_packet_ms: float | None = None
        self._loss_time_ms: float | None = None
        self._pto_count: int = 0

        self._congestion_recovery_start_time_ms: float | None = None
        self._in_recovery: bool = False
        self._ecn_ce_counter: int = 0
        self._persistent_congestion_count: int = 0

        self._sent_packets: dict[int, SentPacket] = {}
        self._acked_pns: set[int] = set()
        self._last_congestion_event_triggered: bool = False
        self._total_acked_packets: int = 0
        self._total_lost_packets: int = 0
        self._total_pto_events: int = 0

    @property
    def cwnd(self) -> float:
        return self._cwnd

    @property
    def ssthresh(self) -> float:
        return self._ssthresh

    @property
    def bytes_in_flight(self) -> int:
        return self._bytes_in_flight

    @property
    def smoothed_rtt(self) -> float:
        return self._smoothed_rtt

    @property
    def rttvar(self) -> float:
        return self._rttvar

    @property
    def min_rtt(self) -> float:
        return self._min_rtt

    @property
    def latest_rtt(self) -> float:
        return self._latest_rtt

    @property
    def pto_count(self) -> int:
        return self._pto_count

    @property
    def in_recovery(self) -> bool:
        return self._in_recovery

    @property
    def persistent_congestion_count(self) -> int:
        return self._persistent_congestion_count

    @property
    def loss_time_ms(self) -> float | None:
        return self._loss_time_ms

    @property
    def largest_acked_packet(self) -> int | None:
        return self._largest_acked_packet

    @property
    def in_flight_packet_numbers(self) -> list[int]:
        return sorted(pn for pn, p in self._sent_packets.items() if p.in_flight)

    def can_send(self, size_bytes: int) -> bool:
        """Return True if congestion window permits transmitting size_bytes."""
        if size_bytes <= 0:
            return True
        return self._bytes_in_flight + size_bytes <= self._cwnd

    def pto_duration_ms(self) -> float:
        """Compute current Probe Timeout interval in milliseconds (with backoff)."""
        base_pto = (
            self._smoothed_rtt
            + max(4.0 * self._rttvar, kGranularity)
            + self.max_ack_delay_ms
        )
        return base_pto * (2 ** self._pto_count)

    def persistent_congestion_duration_ms(self) -> float:
        """Compute RFC 9002 persistent congestion threshold interval in ms."""
        pto_base = (
            self._smoothed_rtt
            + max(4.0 * self._rttvar, kGranularity)
            + self.max_ack_delay_ms
        )
        return float(kPersistentCongestionThreshold) * pto_base

    def on_packet_sent(
        self,
        packet_number: int,
        sent_bytes: int,
        now_ms: float,
        *,
        ack_eliciting: bool = True,
        in_flight: bool = True,
    ) -> SentPacket:
        """Record transmission of a packet and update in-flight accounting."""
        if packet_number in self._sent_packets:
            raise ValueError(f"Duplicate in-flight packet_number: {packet_number}")

        pkt = SentPacket(
            packet_number=packet_number,
            sent_time_ms=float(now_ms),
            sent_bytes=int(sent_bytes),
            ack_eliciting=bool(ack_eliciting),
            in_flight=bool(in_flight),
        )
        self._sent_packets[packet_number] = pkt
        if pkt.in_flight:
            self._bytes_in_flight += pkt.sent_bytes
            if pkt.ack_eliciting:
                self._ack_eliciting_in_flight += 1
                self._time_of_last_ack_eliciting_packet_ms = pkt.sent_time_ms
        return pkt

    def update_rtt(self, latest_rtt_ms: float, ack_delay_ms: float, now_ms: float) -> None:
        """Update min_rtt, smoothed_rtt, and rttvar from a new RTT sample (RFC 9002 §5.3)."""
        if latest_rtt_ms < 0.0 or not math.isfinite(latest_rtt_ms):
            raise ValueError(f"latest_rtt_ms must be finite and >= 0, got {latest_rtt_ms}")
        self._latest_rtt = float(latest_rtt_ms)

        if self._first_rtt_sample_ms is None:
            self._min_rtt = self._latest_rtt
            self._smoothed_rtt = self._latest_rtt
            self._rttvar = self._latest_rtt / 2.0
            self._first_rtt_sample_ms = float(now_ms)
            return

        if self._latest_rtt < self._min_rtt:
            self._min_rtt = self._latest_rtt

        adjusted_ack_delay = min(max(0.0, float(ack_delay_ms)), self.max_ack_delay_ms)
        adjusted_rtt = self._latest_rtt
        if adjusted_rtt >= self._min_rtt + adjusted_ack_delay:
            adjusted_rtt -= adjusted_ack_delay

        rttvar_sample = abs(self._smoothed_rtt - adjusted_rtt)
        self._rttvar = 0.75 * self._rttvar + 0.25 * rttvar_sample
        self._smoothed_rtt = 0.875 * self._smoothed_rtt + 0.125 * adjusted_rtt

    def _in_packet_recovery(self, sent_time_ms: float) -> bool:
        if self._congestion_recovery_start_time_ms is None:
            return False
        return sent_time_ms <= self._congestion_recovery_start_time_ms

    def _on_congestion_event(self, sent_time_ms: float, now_ms: float) -> bool:
        """Enter congestion recovery at most once per epoch and reduce cwnd/ssthresh."""
        if self._in_packet_recovery(sent_time_ms):
            return False
        self._congestion_recovery_start_time_ms = float(now_ms)
        self._in_recovery = True
        self._ssthresh = max(
            self._cwnd * self.loss_reduction_factor,
            float(self.min_window),
        )
        self._cwnd = self._ssthresh
        return True

    def _in_persistent_congestion(self, lost_packets: list[SentPacket]) -> bool:
        """Check RFC 9002 §7.6 persistent congestion across lost ack-eliciting packets."""
        if self._first_rtt_sample_ms is None or not lost_packets:
            return False

        pc_duration = self.persistent_congestion_duration_ms()

        # Filter to ack-eliciting packets sent at or after first_rtt_sample_ms, sorted by PN
        candidates = sorted(
            (
                p
                for p in lost_packets
                if p.ack_eliciting and p.sent_time_ms >= self._first_rtt_sample_ms
            ),
            key=lambda p: p.packet_number,
        )
        if len(candidates) < 2:
            return False

        # Partition into runs where no acknowledged packet number falls strictly between
        # consecutive lost ack-eliciting packets, nor any still-tracked unlost packet in between.
        # Specifically: between two lost packets p_start and p_end, there must be NO intervening
        # acknowledged packet (nor non-lost packet that was acked). Checking that all PNs between
        # p_start and p_end were not acknowledged (and no remaining unlost packet in _sent_packets
        # breaks contiguity of lost packets).
        run_start_pkt = candidates[0]
        prev_pkt = candidates[0]

        for pkt in candidates[1:]:
            has_intervening_acked = any(
                prev_pkt.packet_number < acked_pn < pkt.packet_number
                for acked_pn in self._acked_pns
            )
            has_intervening_unlost = any(
                prev_pkt.packet_number < sent_pn < pkt.packet_number
                for sent_pn in self._sent_packets
            )
            if has_intervening_acked or has_intervening_unlost:
                run_start_pkt = pkt
            else:
                if pkt.sent_time_ms - run_start_pkt.sent_time_ms >= pc_duration:
                    return True
            prev_pkt = pkt

        return False

    def _collect_newly_acked(self, ack: AckFrame) -> list[SentPacket]:
        ranges = ack.normalized_ranges()
        newly_acked: list[SentPacket] = []
        for pn in sorted(self._sent_packets):
            if pn > ack.largest_acked:
                break
            for lo, hi in ranges:
                if lo <= pn <= hi:
                    newly_acked.append(self._sent_packets[pn])
                    break
        return newly_acked

    def on_ack_received(self, ack: AckFrame, now_ms: float) -> dict[str, Any]:
        """Process an incoming ACK frame and update RTT, loss, and cwnd."""
        now_val = float(now_ms)
        newly_acked = self._collect_newly_acked(ack)
        if not newly_acked:
            return {
                "newly_acked": [],
                "lost": [],
                "congestion_event": False,
                "persistent_congestion": False,
            }

        if self._largest_acked_packet is None or ack.largest_acked > self._largest_acked_packet:
            self._largest_acked_packet = ack.largest_acked

        largest_newly_acked = next(
            (p for p in newly_acked if p.packet_number == ack.largest_acked),
            None,
        )
        includes_ack_eliciting = any(p.ack_eliciting for p in newly_acked)
        if largest_newly_acked is not None and includes_ack_eliciting:
            sample_rtt = max(0.0, now_val - largest_newly_acked.sent_time_ms)
            self.update_rtt(sample_rtt, ack.ack_delay_ms, now_val)

        for pkt in newly_acked:
            del self._sent_packets[pkt.packet_number]
            self._acked_pns.add(pkt.packet_number)
            self._total_acked_packets += 1
            if pkt.in_flight:
                self._bytes_in_flight = max(0, self._bytes_in_flight - pkt.sent_bytes)
                if pkt.ack_eliciting:
                    self._ack_eliciting_in_flight = max(0, self._ack_eliciting_in_flight - 1)

        congestion_triggered = False
        if ack.ecn_ce_count > self._ecn_ce_counter:
            self._ecn_ce_counter = ack.ecn_ce_count
            ref_sent_time = (
                largest_newly_acked.sent_time_ms
                if largest_newly_acked is not None
                else max(p.sent_time_ms for p in newly_acked)
            )
            if self._on_congestion_event(ref_sent_time, now_val):
                congestion_triggered = True

        prev_pc_count = self._persistent_congestion_count
        self._last_congestion_event_triggered = False
        lost = self.detect_lost_packets(now_val)
        if self._last_congestion_event_triggered:
            congestion_triggered = True
        persistent_triggered = self._persistent_congestion_count > prev_pc_count

        self._pto_count = 0

        for pkt in newly_acked:
            if not pkt.in_flight:
                continue
            if self._in_packet_recovery(pkt.sent_time_ms):
                continue
            if (
                self._in_recovery
                and self._congestion_recovery_start_time_ms is not None
                and pkt.sent_time_ms > self._congestion_recovery_start_time_ms
            ):
                self._in_recovery = False
            if self._cwnd < self._ssthresh:
                self._cwnd += float(pkt.sent_bytes)
            else:
                self._cwnd += (float(self.max_datagram_size) * float(pkt.sent_bytes)) / self._cwnd

        return {
            "newly_acked": [p.packet_number for p in newly_acked],
            "lost": [p.packet_number for p in lost],
            "congestion_event": congestion_triggered,
            "persistent_congestion": persistent_triggered,
        }

    def detect_lost_packets(self, now_ms: float) -> list[SentPacket]:
        """Detect and remove lost packets by packet threshold and time threshold (RFC 9002 §6.1)."""
        self._last_congestion_event_triggered = False
        if self._largest_acked_packet is None:
            self._loss_time_ms = None
            return []

        now_val = float(now_ms)
        self._loss_time_ms = None

        rtt_ref = max(self._latest_rtt, self._smoothed_rtt)
        loss_delay = max(kTimeThreshold * rtt_ref, kGranularity)
        lost_send_time = now_val - loss_delay

        lost: list[SentPacket] = []
        for pn in sorted(self._sent_packets):
            if pn > self._largest_acked_packet:
                break
            pkt = self._sent_packets[pn]
            time_lost = pkt.sent_time_ms <= lost_send_time
            packet_lost = self._largest_acked_packet >= pn + kPacketThreshold
            if time_lost or packet_lost:
                lost.append(pkt)
            elif pn < self._largest_acked_packet:
                candidate = pkt.sent_time_ms + loss_delay
                if self._loss_time_ms is None or candidate < self._loss_time_ms:
                    self._loss_time_ms = candidate

        for pkt in lost:
            del self._sent_packets[pkt.packet_number]
            self._total_lost_packets += 1
            if pkt.in_flight:
                self._bytes_in_flight = max(0, self._bytes_in_flight - pkt.sent_bytes)
                if pkt.ack_eliciting:
                    self._ack_eliciting_in_flight = max(0, self._ack_eliciting_in_flight - 1)

        in_flight_lost = [p for p in lost if p.in_flight]
        if in_flight_lost:
            largest_lost = max(in_flight_lost, key=lambda p: p.packet_number)
            if self._on_congestion_event(largest_lost.sent_time_ms, now_val):
                self._last_congestion_event_triggered = True

            if self._in_persistent_congestion(in_flight_lost):
                self._cwnd = float(self.min_window)
                self._congestion_recovery_start_time_ms = None
                self._in_recovery = False
                self._persistent_congestion_count += 1
                self._last_congestion_event_triggered = True

        return lost

    def get_loss_or_pto_timer(self, now_ms: float) -> tuple[str | None, float | None]:
        """Return (timer_kind, deadline_ms) for the active loss or PTO timer."""
        del now_ms
        if self._loss_time_ms is not None:
            return ("loss", self._loss_time_ms)
        if self._ack_eliciting_in_flight == 0 or self._time_of_last_ack_eliciting_packet_ms is None:
            return (None, None)
        return ("pto", self._time_of_last_ack_eliciting_packet_ms + self.pto_duration_ms())

    def on_loss_detection_timeout(self, now_ms: float) -> dict[str, Any]:
        """Handle expiration of the active loss detection or PTO timer."""
        now_val = float(now_ms)
        if self._loss_time_ms is not None:
            lost = self.detect_lost_packets(now_val)
            return {
                "action": "loss_detection",
                "lost": [p.packet_number for p in lost],
                "probe_packets": 0,
                "pto_count": self._pto_count,
            }

        self._pto_count += 1
        self._total_pto_events += 1
        probes = 2 if self._ack_eliciting_in_flight > 0 else 1
        return {
            "action": "pto",
            "lost": [],
            "probe_packets": probes,
            "pto_count": self._pto_count,
        }

    def snapshot_state(self) -> dict[str, Any]:
        """Return a deterministic diagnostic snapshot of controller metrics."""
        return {
            "cwnd": self._cwnd,
            "ssthresh": self._ssthresh,
            "bytes_in_flight": self._bytes_in_flight,
            "smoothed_rtt": self._smoothed_rtt,
            "rttvar": self._rttvar,
            "min_rtt": self._min_rtt,
            "latest_rtt": self._latest_rtt,
            "pto_count": self._pto_count,
            "in_recovery": self._in_recovery,
            "persistent_congestion_count": self._persistent_congestion_count,
            "loss_time_ms": self._loss_time_ms,
            "largest_acked_packet": self._largest_acked_packet,
            "tracked_packets": len(self._sent_packets),
            "total_acked_packets": self._total_acked_packets,
            "total_lost_packets": self._total_lost_packets,
            "total_pto_events": self._total_pto_events,
        }
