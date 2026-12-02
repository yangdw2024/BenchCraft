"""Deterministic Raft consensus state machine (Fixed implementation)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class LogEntry:
    term: int
    command: Any


@dataclass(frozen=True)
class RequestVoteReq:
    term: int
    candidate_id: str
    last_log_index: int
    last_log_term: int


@dataclass(frozen=True)
class RequestVoteResp:
    term: int
    vote_granted: bool
    voter_id: str = ""


@dataclass(frozen=True)
class AppendEntriesReq:
    term: int
    leader_id: str
    prev_log_index: int
    prev_log_term: int
    entries: tuple[LogEntry, ...]
    leader_commit: int


@dataclass(frozen=True)
class AppendEntriesResp:
    term: int
    success: bool
    match_index: int
    follower_id: str = ""


class RaftNode:
    """Deterministic Raft consensus node following Raft Figure 2."""

    def __init__(
        self,
        node_id: str,
        peers: list[str],
        election_timeout: int = 5,
        heartbeat_interval: int = 2,
    ) -> None:
        if election_timeout < 1 or heartbeat_interval < 1:
            raise ValueError("election_timeout and heartbeat_interval must be >= 1")
        self.node_id: str = node_id
        self.peers: list[str] = sorted({p for p in peers if p != node_id})
        self.election_timeout: int = election_timeout
        self.heartbeat_interval: int = heartbeat_interval

        # Persistent state
        self.current_term: int = 0
        self.voted_for: str | None = None
        self.log: list[LogEntry] = []

        # Volatile state on all servers
        self.role: str = "follower"
        self.commit_index: int = 0
        self.last_applied: int = 0
        self.applied_commands: list[Any] = []
        self.election_elapsed: int = 0
        self.heartbeat_elapsed: int = 0
        self.votes_received: set[str] = set()

        # Volatile state on leaders
        self.next_index: dict[str, int] = {}
        self.match_index: dict[str, int] = {}

        # Outgoing RPC queue: list of (target_peer_id, message)
        self.outbox: list[tuple[str, Any]] = []

    @property
    def last_log_index(self) -> int:
        return len(self.log)

    @property
    def last_log_term(self) -> int:
        return self.log[-1].term if self.log else 0

    @property
    def quorum_size(self) -> int:
        return (len(self.peers) + 1) // 2 + 1

    def log_term_at(self, index: int) -> int:
        if index == 0:
            return 0
        if 1 <= index <= len(self.log):
            return self.log[index - 1].term
        raise IndexError(f"Log index {index} out of bounds (len={len(self.log)})")

    def drain_outbox(self) -> list[tuple[str, Any]]:
        msgs = list(self.outbox)
        self.outbox.clear()
        return msgs

    def _step_down(self, new_term: int) -> None:
        """Transition to follower on observing a strictly higher term."""
        if new_term > self.current_term:
            self.current_term = new_term
            self.role = "follower"
            self.voted_for = None
            self.votes_received.clear()
            self.heartbeat_elapsed = 0

    def _become_leader(self) -> None:
        self.role = "leader"
        self.heartbeat_elapsed = 0
        self.election_elapsed = 0
        next_idx = self.last_log_index + 1
        self.next_index = {p: next_idx for p in self.peers}
        self.match_index = {p: 0 for p in self.peers}
        for peer in self.peers:
            self.send_append_entries(peer)

    def tick(self) -> list[tuple[str, Any]]:
        """Advance logical clock by one tick and return queued outbound RPCs."""
        if self.role == "leader":
            self.heartbeat_elapsed += 1
            if self.heartbeat_elapsed >= self.heartbeat_interval:
                self.heartbeat_elapsed = 0
                for peer in self.peers:
                    self.send_append_entries(peer)
        else:
            self.election_elapsed += 1
            if self.election_elapsed >= self.election_timeout:
                return self.start_election()
        return self.drain_outbox()

    def start_election(self) -> list[tuple[str, Any]]:
        """Begin a new election in current_term + 1."""
        self.current_term += 1
        self.role = "candidate"
        self.voted_for = self.node_id
        self.votes_received = {self.node_id}
        self.election_elapsed = 0

        if len(self.votes_received) >= self.quorum_size:
            self._become_leader()
            return self.drain_outbox()

        req = RequestVoteReq(
            term=self.current_term,
            candidate_id=self.node_id,
            last_log_index=self.last_log_index,
            last_log_term=self.last_log_term,
        )
        for peer in self.peers:
            self.outbox.append((peer, req))
        return self.drain_outbox()

    def propose(self, command: Any) -> int:
        """Append a client command on the leader and replicate to peers."""
        if self.role != "leader":
            raise RuntimeError(f"Node {self.node_id} is {self.role}, not leader")
        self.log.append(LogEntry(term=self.current_term, command=command))
        if self.quorum_size == 1:
            self.commit_index = self.last_log_index
            self.apply_committed()
        else:
            for peer in self.peers:
                self.send_append_entries(peer)
        return self.last_log_index

    def send_append_entries(self, peer: str) -> AppendEntriesReq:
        """Build and enqueue an AppendEntriesReq for a specific peer."""
        next_idx = self.next_index.get(peer, self.last_log_index + 1)
        prev_idx = next_idx - 1
        prev_term = self.log_term_at(prev_idx) if prev_idx >= 0 else 0
        entries = tuple(self.log[prev_idx:]) if prev_idx >= 0 else tuple(self.log)
        req = AppendEntriesReq(
            term=self.current_term,
            leader_id=self.node_id,
            prev_log_index=prev_idx,
            prev_log_term=prev_term,
            entries=entries,
            leader_commit=self.commit_index,
        )
        self.outbox.append((peer, req))
        return req

    def handle_request_vote(self, req: RequestVoteReq) -> RequestVoteResp:
        """Process an incoming RequestVote RPC."""
        if req.term > self.current_term:
            self._step_down(req.term)

        if req.term < self.current_term:
            return RequestVoteResp(
                term=self.current_term,
                vote_granted=False,
                voter_id=self.node_id,
            )

        # Fix Bug 1: election safety - compare last log term, then last log index
        log_up_to_date = (
            req.last_log_term > self.last_log_term
            or (req.last_log_term == self.last_log_term and req.last_log_index >= self.last_log_index)
        )
        can_vote = self.voted_for is None or self.voted_for == req.candidate_id

        if can_vote and log_up_to_date:
            self.voted_for = req.candidate_id
            self.election_elapsed = 0
            return RequestVoteResp(
                term=self.current_term,
                vote_granted=True,
                voter_id=self.node_id,
            )

        return RequestVoteResp(
            term=self.current_term,
            vote_granted=False,
            voter_id=self.node_id,
        )

    def handle_request_vote_resp(self, resp: RequestVoteResp) -> None:
        """Process a RequestVote response on a candidate."""
        if resp.term > self.current_term:
            self._step_down(resp.term)
            return

        if self.role != "candidate" or resp.term != self.current_term:
            return

        if resp.vote_granted:
            voter = resp.voter_id or f"peer-{len(self.votes_received)}"
            self.votes_received.add(voter)
            if len(self.votes_received) >= self.quorum_size:
                self._become_leader()

    def handle_append_entries(self, req: AppendEntriesReq) -> AppendEntriesResp:
        """Process an incoming AppendEntries RPC."""
        if req.term >= self.current_term:
            self.election_elapsed = 0

        if req.term < self.current_term:
            return AppendEntriesResp(
                term=self.current_term,
                success=False,
                match_index=0,
                follower_id=self.node_id,
            )

        if req.term > self.current_term:
            self._step_down(req.term)
        elif self.role == "candidate":
            self.role = "follower"
            self.votes_received.clear()

        # Check prev_log_index / prev_log_term consistency
        if req.prev_log_index > self.last_log_index:
            return AppendEntriesResp(
                term=self.current_term,
                success=False,
                match_index=self.last_log_index,
                follower_id=self.node_id,
            )

        if req.prev_log_index > 0 and self.log_term_at(req.prev_log_index) != req.prev_log_term:
            return AppendEntriesResp(
                term=self.current_term,
                success=False,
                match_index=req.prev_log_index - 1,
                follower_id=self.node_id,
            )

        # Fix Bug 3: check existing entries before truncating
        conflict_idx = -1
        for i, entry in enumerate(req.entries):
            idx = req.prev_log_index + 1 + i
            if idx <= self.last_log_index:
                if self.log[idx - 1].term != entry.term:
                    conflict_idx = idx
                    break
            else:
                break

        if conflict_idx != -1:
            self.log = self.log[: conflict_idx - 1]
            self.log.extend(req.entries[conflict_idx - 1 - req.prev_log_index:])
        else:
            # Append any new entries not already present
            existing_end = req.prev_log_index + len(req.entries)
            if existing_end > self.last_log_index:
                num_existing = self.last_log_index - req.prev_log_index
                self.log.extend(req.entries[num_existing:])

        if req.leader_commit > self.commit_index:
            self.commit_index = min(req.leader_commit, self.last_log_index)
            self.apply_committed()

        return AppendEntriesResp(
            term=self.current_term,
            success=True,
            match_index=req.prev_log_index + len(req.entries),
            follower_id=self.node_id,
        )

    def handle_append_entries_resp(self, resp: AppendEntriesResp) -> None:
        """Process an AppendEntries response on the leader."""
        if resp.term > self.current_term:
            self._step_down(resp.term)
            return

        if self.role != "leader" or resp.term != self.current_term:
            return

        peer = resp.follower_id
        if peer not in self.next_index:
            return

        if resp.success:
            if resp.match_index > self.match_index[peer]:
                self.match_index[peer] = resp.match_index
            self.next_index[peer] = max(self.next_index[peer], resp.match_index + 1)
            self._advance_commit_index()
        else:
            # Fix Bug 6: clamp next_index to >= 1 to prevent underflow
            self.next_index[peer] = max(1, min(self.next_index.get(peer, 2) - 1, resp.match_index + 1))

    def _advance_commit_index(self) -> None:
        """Advance leader commit_index if a majority has replicated an index."""
        for n in range(self.last_log_index, self.commit_index, -1):
            if self.log_term_at(n) != self.current_term:
                continue
            replicated = 1 + sum(1 for p in self.peers if self.match_index.get(p, 0) >= n)
            if replicated >= self.quorum_size:
                self.commit_index = n
                self.apply_committed()
                break

    def apply_committed(self) -> list[Any]:
        """Apply all committed entries not yet applied to the state machine."""
        newly_applied: list[Any] = []
        while self.last_applied < self.commit_index:
            self.last_applied += 1
            cmd = self.log[self.last_applied - 1].command
            self.applied_commands.append(cmd)
            newly_applied.append(cmd)
        return newly_applied
