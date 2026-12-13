"""The single public room: membership registry and deterministic dispatcher.

The registry and the sequence counter are owned by the event loop: every method here is
synchronous (no ``await``), so a join, a leave or a chat is assigned its ``server_seq`` and
fanned out to every member's output queue in one uninterrupted step. All members therefore
see the same events in the same order, and a member that joins later never receives
anything numbered before its join.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from .protocol import encode_frame, msg, nick_key, utc_now

if TYPE_CHECKING:  # pragma: no cover
    pass


class Member(Protocol):
    nickname: str | None

    def send_frame(self, frame: bytes) -> bool: ...


class Room:
    def __init__(self) -> None:
        self._members: dict[str, Member] = {}
        self._seq = 0

    # -- membership -------------------------------------------------------
    def claim(self, member: Member, nickname: str) -> bool:
        """Reserve ``nickname`` (case-insensitive) for ``member``. False if taken."""
        key = nick_key(nickname)
        if key in self._members:
            return False
        self._members[key] = member
        member.nickname = nickname
        return True

    def release(self, member: Member) -> bool:
        """Remove ``member`` and announce LEAVE once. Returns True if it was a member."""
        if member.nickname is None:
            return False
        key = nick_key(member.nickname)
        if self._members.get(key) is not member:
            return False
        del self._members[key]
        self.broadcast(msg("LEAVE", nickname=member.nickname, server_seq=self._next_seq()))
        return True

    def announce_join(self, member: Member) -> int:
        seq = self._next_seq()
        self.broadcast(msg("JOIN", nickname=member.nickname, server_seq=seq))
        return seq

    def nicknames(self) -> list[str]:
        return sorted((m.nickname for m in self._members.values() if m.nickname), key=str.lower)

    def __len__(self) -> int:
        return len(self._members)

    def __contains__(self, member: object) -> bool:
        return any(m is member for m in self._members.values())

    @property
    def last_seq(self) -> int:
        return self._seq

    # -- dispatch ---------------------------------------------------------
    def publish_chat(self, sender: Member, client_msg_id: str, text: str) -> int:
        """Number a chat message, send MESSAGE to every member, then ACK to the sender."""
        seq = self._next_seq()
        self.broadcast(
            msg(
                "MESSAGE",
                server_seq=seq,
                sender=sender.nickname,  # identity comes from the session, never the client
                text=text,
                sent_at=utc_now(),
                client_msg_id=client_msg_id,
            )
        )
        sender.send_frame(encode_frame(msg("ACK", client_msg_id=client_msg_id, server_seq=seq)))
        return seq

    def broadcast(self, message: dict) -> None:
        frame = encode_frame(message)
        for member in list(self._members.values()):
            member.send_frame(frame)  # a full queue closes that member only

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq
