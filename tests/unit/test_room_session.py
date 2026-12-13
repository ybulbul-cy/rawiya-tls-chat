from __future__ import annotations

import json

from rawiya import protocol as p
from rawiya.room import Room
from rawiya.session import DedupWindow, TokenBucket


class FakeMember:
    def __init__(self, accept: bool = True) -> None:
        self.nickname = None
        self.frames: list[dict] = []
        self.accept = accept

    def send_frame(self, frame: bytes) -> bool:
        if not self.accept:
            return False
        self.frames.append(json.loads(frame[4:]))
        return True


def test_claim_is_case_insensitive_and_release_frees_name():
    room = Room()
    a, b = FakeMember(), FakeMember()
    assert room.claim(a, "Nadia_K7")
    assert not room.claim(b, "nadia_k7")
    assert room.release(a)
    assert not room.release(a)  # second release is a no-op: LEAVE only once
    assert room.claim(b, "NADIA_k7")


def test_sequence_and_fan_out_order():
    room = Room()
    members = [FakeMember() for _ in range(3)]
    for m, n in zip(members, ["nadia_k7", "tariq_q2", "selma_x9"]):
        room.claim(m, n)
        room.announce_join(m)
    seq = room.publish_chat(members[1], "id-1", "مرحبا")
    assert seq == 4
    for m in members:
        msgs = [f for f in m.frames if f["type"] == "MESSAGE"]
        assert msgs == [msgs[0]] and msgs[0]["sender"] == "tariq_q2" and msgs[0]["server_seq"] == 4
    acks = [f for f in members[1].frames if f["type"] == "ACK"]
    assert acks == [p.msg("ACK", client_msg_id="id-1", server_seq=4)]
    assert all(not any(f["type"] == "ACK" for f in m.frames) for m in (members[0], members[2]))
    # the third member joined last and never saw anything numbered before its own JOIN
    assert [f["server_seq"] for f in members[2].frames if "server_seq" in f] == [3, 4]


def test_release_broadcasts_leave_to_remaining_only():
    room = Room()
    a, b = FakeMember(), FakeMember()
    room.claim(a, "nadia_k7")
    room.claim(b, "tariq_q2")
    room.release(a)
    assert a.frames == []
    assert b.frames == [p.msg("LEAVE", nickname="nadia_k7", server_seq=1)]
    assert room.nicknames() == ["tariq_q2"] and len(room) == 1 and b in room and a not in room


def test_full_member_does_not_block_others():
    room = Room()
    stuck, ok = FakeMember(accept=False), FakeMember()
    room.claim(stuck, "nadia_k7")
    room.claim(ok, "tariq_q2")
    room.publish_chat(ok, "id", "x")
    assert [f["type"] for f in ok.frames] == ["MESSAGE", "ACK"]


def test_release_of_unknown_member():
    room = Room()
    assert not room.release(FakeMember())
    m = FakeMember()
    m.nickname = "ghost_77"
    assert not room.release(m)
    assert room.last_seq == 0


def test_nicknames_sorted_case_insensitively():
    room = Room()
    for n in ["zeta_1", "Alpha_2", "beta_3"]:
        room.claim(FakeMember(), n)
    assert room.nicknames() == ["Alpha_2", "beta_3", "zeta_1"]


def test_token_bucket_burst_then_rate():
    now = [0.0]
    b = TokenBucket(rate=5, burst=10, clock=lambda: now[0])
    assert sum(b.take() for _ in range(15)) == 10
    now[0] += 1.0
    assert sum(b.take() for _ in range(15)) == 5
    now[0] += 100.0
    assert sum(b.take() for _ in range(15)) == 10  # never more than the burst


def test_dedup_window_keeps_last_n():
    d = DedupWindow(256)
    for i in range(300):
        d.remember(f"id{i}", f"text{i}", i + 1)
    assert len(d) == 256
    assert d.lookup("id0") is None and d.lookup("id43") is None
    assert d.lookup("id44") == (DedupWindow.digest("text44"), 45)
    assert d.lookup("id299")[1] == 300
