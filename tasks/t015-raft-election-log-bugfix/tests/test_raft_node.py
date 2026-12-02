"""Rigorous 20-test suite for RaftNode (T-015) including deterministic cluster simulator."""
from __future__ import annotations

import ast
import inspect
import sys
from collections import deque
from pathlib import Path

import pytest

import raft_node
from raft_node import (
    AppendEntriesReq,
    AppendEntriesResp,
    LogEntry,
    RaftNode,
    RequestVoteReq,
    RequestVoteResp,
)


class ClusterSim:
    """Deterministic multi-node network simulator supporting partitions and reordering."""

    def __init__(self, node_ids: list[str], timeouts: dict[str, int] | None = None) -> None:
        self.nodes: dict[str, RaftNode] = {}
        for i, nid in enumerate(node_ids):
            to = (timeouts or {}).get(nid, 4 + i * 2)
            self.nodes[nid] = RaftNode(nid, [p for p in node_ids if p != nid], election_timeout=to, heartbeat_interval=2)
        self.partitioned: set[tuple[str, str]] = set()
        self.queue: deque[tuple[str, str, object]] = deque()
        self.leaders_by_term: dict[int, set[str]] = {}

    def disconnect(self, group_a: set[str], group_b: set[str]) -> None:
        for a in group_a:
            for b in group_b:
                self.partitioned.add((a, b))
                self.partitioned.add((b, a))

    def heal(self) -> None:
        self.partitioned.clear()

    def _enqueue(self, src: str, msgs: list[tuple[str, object]]) -> None:
        for dst, msg in msgs:
            if (src, dst) not in self.partitioned:
                self.queue.append((src, dst, msg))

    def record_leaders(self) -> None:
        for nid, node in self.nodes.items():
            if node.role == "leader":
                self.leaders_by_term.setdefault(node.current_term, set()).add(nid)

    def deliver_all(self, reverse: bool = False, max_steps: int = 2000) -> int:
        delivered = 0
        while self.queue and delivered < max_steps:
            src, dst, msg = self.queue.pop() if reverse else self.queue.popleft()
            if (src, dst) in self.partitioned:
                continue
            target = self.nodes[dst]
            if isinstance(msg, RequestVoteReq):
                resp = target.handle_request_vote(msg)
                self._enqueue(dst, [(src, resp)])
            elif isinstance(msg, RequestVoteResp):
                target.handle_request_vote_resp(msg)
                self._enqueue(dst, target.drain_outbox())
            elif isinstance(msg, AppendEntriesReq):
                resp = target.handle_append_entries(msg)
                self._enqueue(dst, [(src, resp)])
            elif isinstance(msg, AppendEntriesResp):
                target.handle_append_entries_resp(msg)
                self._enqueue(dst, target.drain_outbox())
            self.record_leaders()
            delivered += 1
        return delivered

    def step(self, ticks: int = 1, reverse: bool = False) -> None:
        for _ in range(ticks):
            for nid in sorted(self.nodes):
                self._enqueue(nid, self.nodes[nid].tick())
            self.deliver_all(reverse=reverse)
            self.record_leaders()

    def leaders(self) -> list[RaftNode]:
        return [n for n in self.nodes.values() if n.role == "leader"]


# --- 1. Basic initialization & single-node cluster ---


def test_01_single_node_election_and_propose():
    node = RaftNode("n1", peers=[], election_timeout=2)
    assert node.quorum_size == 1
    assert node.role == "follower"
    node.tick()
    assert node.role == "follower"
    node.tick()
    assert node.role == "leader"
    assert node.current_term == 1
    idx = node.propose("set x=1")
    assert idx == 1
    assert node.commit_index == 1
    assert node.applied_commands == ["set x=1"]


def test_02_propose_rejected_on_non_leader():
    node = RaftNode("n1", peers=["n2", "n3"])
    with pytest.raises(RuntimeError):
        node.propose("cmd")


# --- 2. Bug 1: §5.4.1 RequestVote log up-to-date tie-break ---


def test_03_vote_rejects_shorter_log_same_term_bug1():
    voter = RaftNode("n1", peers=["n2", "n3"])
    voter.current_term = 2
    voter.log = [LogEntry(1, "a"), LogEntry(2, "b"), LogEntry(2, "c")]

    # Candidate has same last_log_term (2) but shorter log (index 2 < 3)
    req = RequestVoteReq(term=3, candidate_id="n2", last_log_index=2, last_log_term=2)
    resp = voter.handle_request_vote(req)
    assert resp.term == 3
    assert resp.vote_granted is False
    assert voter.voted_for is None


def test_04_vote_accepts_equal_or_longer_log_same_term_bug1():
    voter = RaftNode("n1", peers=["n2", "n3"])
    voter.current_term = 2
    voter.log = [LogEntry(1, "a"), LogEntry(2, "b")]

    req = RequestVoteReq(term=3, candidate_id="n2", last_log_index=2, last_log_term=2)
    resp = voter.handle_request_vote(req)
    assert resp.vote_granted is True
    assert voter.voted_for == "n2"


def test_05_vote_accepts_higher_term_even_if_shorter_log():
    voter = RaftNode("n1", peers=["n2", "n3"])
    voter.current_term = 2
    voter.log = [LogEntry(1, "a"), LogEntry(1, "b"), LogEntry(1, "c")]

    # Candidate has fewer entries (1) but higher last_log_term (2 > 1)
    req = RequestVoteReq(term=3, candidate_id="n2", last_log_index=1, last_log_term=2)
    resp = voter.handle_request_vote(req)
    assert resp.vote_granted is True


def test_06_vote_rejects_lower_last_log_term_even_if_longer():
    voter = RaftNode("n1", peers=["n2", "n3"])
    voter.current_term = 3
    voter.log = [LogEntry(3, "x")]

    req = RequestVoteReq(term=4, candidate_id="n2", last_log_index=5, last_log_term=2)
    resp = voter.handle_request_vote(req)
    assert resp.vote_granted is False


# --- 3. Bug 2: §5.4.2 Figure 8 commit rule ---


def test_07_figure8_leader_must_not_commit_previous_term_entry_directly_bug2():
    """Exact Raft Figure 8 scenario: Leader in term 4 replicates term-2 entry to majority."""
    leader = RaftNode("s1", peers=["s2", "s3", "s4", "s5"])
    leader.current_term = 4
    leader.log = [LogEntry(1, "c1"), LogEntry(2, "c2")]
    leader._become_leader()
    leader.drain_outbox()

    # s2 and s3 acknowledge index 2 (now 3/5 nodes have index 2, which is from term 2 < 4)
    leader.handle_append_entries_resp(AppendEntriesResp(term=4, success=True, match_index=2, follower_id="s2"))
    leader.handle_append_entries_resp(AppendEntriesResp(term=4, success=True, match_index=2, follower_id="s3"))

    # MUST NOT commit index 2 directly because log[2].term == 2 != current_term (4)!
    assert leader.commit_index == 0
    assert leader.applied_commands == []


def test_08_figure8_commits_previous_term_indirectly_once_current_term_replicated():
    """Once leader replicates a current-term entry to majority, earlier entries commit too."""
    leader = RaftNode("s1", peers=["s2", "s3", "s4", "s5"])
    leader.current_term = 4
    leader.log = [LogEntry(1, "c1"), LogEntry(2, "c2")]
    leader._become_leader()
    leader.drain_outbox()

    idx3 = leader.propose("c3")
    assert idx3 == 3
    assert leader.log[2].term == 4

    leader.handle_append_entries_resp(AppendEntriesResp(term=4, success=True, match_index=3, follower_id="s2"))
    assert leader.commit_index == 0  # Only 2/5 so far

    leader.handle_append_entries_resp(AppendEntriesResp(term=4, success=True, match_index=3, follower_id="s3"))
    assert leader.commit_index == 3  # 3/5 have term-4 entry at index 3 -> commits 1..3
    assert leader.applied_commands == ["c1", "c2", "c3"]


# --- 4. Bug 3: Out-of-order stale AppendEntries suffix preservation ---


def test_09_stale_shorter_append_entries_preserves_matching_suffix_bug3():
    follower = RaftNode("f1", peers=["l1", "f2"])
    follower.current_term = 3
    follower.log = [LogEntry(1, "a"), LogEntry(2, "b"), LogEntry(3, "c"), LogEntry(3, "d")]
    follower.commit_index = 4
    follower.apply_committed()

    # Out-of-order delayed RPC from same leader carrying only index 2 ("b")
    stale_req = AppendEntriesReq(
        term=3,
        leader_id="l1",
        prev_log_index=1,
        prev_log_term=1,
        entries=(LogEntry(2, "b"),),
        leader_commit=2,
    )
    resp = follower.handle_append_entries(stale_req)
    assert resp.success is True
    assert len(follower.log) == 4
    assert [e.command for e in follower.log] == ["a", "b", "c", "d"]
    assert follower.commit_index == 4


def test_10_empty_heartbeat_with_earlier_prev_index_does_not_truncate_log_bug3():
    follower = RaftNode("f1", peers=["l1", "f2"])
    follower.current_term = 2
    follower.log = [LogEntry(1, "x"), LogEntry(2, "y"), LogEntry(2, "z")]

    hb = AppendEntriesReq(
        term=2,
        leader_id="l1",
        prev_log_index=1,
        prev_log_term=1,
        entries=(),
        leader_commit=1,
    )
    resp = follower.handle_append_entries(hb)
    assert resp.success is True
    assert len(follower.log) == 3
    assert [e.command for e in follower.log] == ["x", "y", "z"]


def test_11_conflicting_entry_truncates_only_from_conflict_point():
    follower = RaftNode("f1", peers=["l1", "f2"])
    follower.current_term = 4
    follower.log = [LogEntry(1, "a"), LogEntry(2, "old_b"), LogEntry(2, "old_c")]

    # Index 1 matches (term 1), index 2 conflicts (term 3 != 2)
    req = AppendEntriesReq(
        term=4,
        leader_id="l1",
        prev_log_index=0,
        prev_log_term=0,
        entries=(LogEntry(1, "a"), LogEntry(3, "new_b")),
        leader_commit=2,
    )
    resp = follower.handle_append_entries(req)
    assert resp.success is True
    assert follower.log == [LogEntry(1, "a"), LogEntry(3, "new_b")]
    assert follower.commit_index == 2


# --- 5. Bug 4: Step-down resets voted_for ---


def test_12_step_down_resets_voted_for_in_new_term_bug4():
    node = RaftNode("n1", peers=["n2", "n3"])
    # Vote for n2 in term 1
    r1 = node.handle_request_vote(RequestVoteReq(term=1, candidate_id="n2", last_log_index=0, last_log_term=0))
    assert r1.vote_granted is True
    assert node.voted_for == "n2"

    # Receive RequestVote from n3 in term 2 -> must step down, reset voted_for, and grant vote
    r2 = node.handle_request_vote(RequestVoteReq(term=2, candidate_id="n3", last_log_index=0, last_log_term=0))
    assert r2.term == 2
    assert r2.vote_granted is True
    assert node.voted_for == "n3"


def test_13_leader_steps_down_on_higher_term_append_entries_resp_and_can_vote_bug4():
    leader = RaftNode("n1", peers=["n2", "n3"])
    leader.start_election()  # term 1, voted_for = "n1"
    leader.handle_request_vote_resp(RequestVoteResp(term=1, vote_granted=True, voter_id="n2"))
    assert leader.role == "leader"

    # Receives response with higher term 3
    leader.handle_append_entries_resp(AppendEntriesResp(term=3, success=False, match_index=0, follower_id="n3"))
    assert leader.role == "follower"
    assert leader.current_term == 3
    assert leader.voted_for is None

    # Must now be able to vote for n3 in term 3
    rv = leader.handle_request_vote(RequestVoteReq(term=3, candidate_id="n3", last_log_index=0, last_log_term=0))
    assert rv.vote_granted is True


# --- 6. Bug 5: Stale leader must not reset election timer ---


def test_14_stale_leader_append_entries_does_not_reset_election_timer_bug5():
    follower = RaftNode("f1", peers=["l1", "f2"], election_timeout=4)
    follower.current_term = 5
    follower.election_elapsed = 3

    stale_hb = AppendEntriesReq(
        term=2,
        leader_id="l1",
        prev_log_index=0,
        prev_log_term=0,
        entries=(),
        leader_commit=0,
    )
    resp = follower.handle_append_entries(stale_hb)
    assert resp.success is False
    assert resp.term == 5
    assert follower.election_elapsed == 3  # MUST NOT be reset to 0!

    # Next tick must trigger election in term 6
    follower.tick()
    assert follower.role == "candidate"
    assert follower.current_term == 6


def test_15_valid_leader_heartbeat_does_reset_election_timer():
    follower = RaftNode("f1", peers=["l1", "f2"], election_timeout=4)
    follower.current_term = 5
    follower.election_elapsed = 3

    valid_hb = AppendEntriesReq(
        term=5,
        leader_id="l1",
        prev_log_index=0,
        prev_log_term=0,
        entries=(),
        leader_commit=0,
    )
    resp = follower.handle_append_entries(valid_hb)
    assert resp.success is True
    assert follower.election_elapsed == 0


# --- 7. Bug 6: next_index clamping >= 1 ---


def test_16_next_index_never_underflows_below_one_bug6():
    leader = RaftNode("l1", peers=["f1", "f2"])
    leader.current_term = 2
    leader.log = [LogEntry(2, "a")]
    leader._become_leader()
    leader.drain_outbox()

    # Repeated failures from f1 must clamp next_index["f1"] at 1
    for _ in range(5):
        leader.handle_append_entries_resp(AppendEntriesResp(term=2, success=False, match_index=0, follower_id="f1"))
        assert leader.next_index["f1"] >= 1

    assert leader.next_index["f1"] == 1
    req = leader.send_append_entries("f1")
    assert req.prev_log_index == 0
    assert req.prev_log_term == 0
    assert req.entries == (LogEntry(2, "a"),)


# --- 8. Multi-node deterministic simulator tests ---


def test_17_five_node_election_replication_and_apply():
    sim = ClusterSim(["n1", "n2", "n3", "n4", "n5"])
    sim.step(ticks=10)
    leaders = sim.leaders()
    assert len(leaders) == 1
    leader = leaders[0]

    for cmd in ("k1=1", "k2=2", "k3=3"):
        leader.propose(cmd)
        sim._enqueue(leader.node_id, leader.drain_outbox())
    sim.step(ticks=6)

    for node in sim.nodes.values():
        assert node.commit_index == 3
        assert node.applied_commands == ["k1=1", "k2=2", "k3=3"]


def test_18_partition_heal_stale_leader_stepdown_and_log_convergence():
    sim = ClusterSim(["n1", "n2", "n3", "n4", "n5"], timeouts={"n1": 3, "n2": 6, "n3": 8, "n4": 10, "n5": 12})
    sim.step(ticks=6)
    old_leader = sim.leaders()[0]
    old_id = old_leader.node_id

    old_leader.propose("before_partition")
    sim._enqueue(old_id, old_leader.drain_outbox())
    sim.step(ticks=4)

    # Isolate old leader into minority {old_id} vs majority
    majority = {nid for nid in sim.nodes if nid != old_id}
    sim.disconnect({old_id}, majority)

    # Old leader accepts uncommitted writes on minority side
    old_leader.propose("stale_minority_write")
    sim._enqueue(old_id, old_leader.drain_outbox())

    # Majority elects a new leader and commits new entries
    sim.step(ticks=15)
    maj_leaders = [sim.nodes[nid] for nid in majority if sim.nodes[nid].role == "leader"]
    assert len(maj_leaders) == 1
    new_leader = maj_leaders[0]
    assert new_leader.current_term > old_leader.current_term

    new_leader.propose("after_partition_1")
    new_leader.propose("after_partition_2")
    sim._enqueue(new_leader.node_id, new_leader.drain_outbox())
    sim.step(ticks=6)

    # Heal partition -> old leader must step down and converge to majority log
    sim.heal()
    sim.step(ticks=12)

    assert old_leader.role == "follower"
    expected = ["before_partition", "after_partition_1", "after_partition_2"]
    for node in sim.nodes.values():
        assert node.applied_commands == expected


def test_19_election_safety_and_reordered_delivery_invariants():
    sim = ClusterSim(["n1", "n2", "n3", "n4", "n5"], timeouts={"n1": 3, "n2": 4, "n3": 5, "n4": 6, "n5": 7})
    sim.step(ticks=8, reverse=True)
    leaders = sim.leaders()
    assert len(leaders) == 1
    leader = leaders[0]

    for i in range(5):
        leader.propose(f"cmd-{i}")
        sim._enqueue(leader.node_id, leader.drain_outbox())
        # Deliver in reverse order to stress out-of-order RPC handling
        sim.deliver_all(reverse=True)
    sim.step(ticks=6, reverse=True)

    # Election Safety: at most one leader per term
    for term, term_leaders in sim.leaders_by_term.items():
        assert len(term_leaders) <= 1, f"Multiple leaders in term {term}: {term_leaders}"

    # State Machine Safety: identical applied command prefix on all nodes
    expected = [f"cmd-{i}" for i in range(5)]
    for node in sim.nodes.values():
        assert node.applied_commands == expected


def test_20_zero_third_party_imports_and_no_sleep():
    src_path = Path(inspect.getsourcefile(raft_node))
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    stdlib = sys.stdlib_module_names
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root in stdlib, f"Third-party import disallowed: {root}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            assert root in stdlib, f"Third-party import disallowed: {root}"
        elif isinstance(node, ast.Attribute) and node.attr == "sleep":
            pytest.fail("time.sleep / asyncio.sleep is disallowed in deterministic RaftNode")
