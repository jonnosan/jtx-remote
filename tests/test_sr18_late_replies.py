"""SR18 driver: a reply that arrives after its timeout is never taken for the next request.

A call reply carries no address, so after a timeout the next request first sends one ping and reads past everything
before that ping's reply; a peek or poke reply for another address is a stray (skipped and counted). Nothing is ever
sent again by itself: a call that timed out stays failed. Without a timeout, the frames are exactly as before."""
import pytest

from jtxremote.devices import sr18 as S


class LatePort:
    """FakeSR18 behind a port whose replies can be held back and delivered late: `hold()` keeps the replies to the
    next message, and they arrive just after the message sent after it (past that request's drain)."""

    def __init__(self, **kw):
        self.sim = S.FakeSR18(**kw)
        self.q, self.held, self.sent = [], None, []
        self._hold = False
        self.answer = True

    def hold(self):
        self._hold = True

    def send(self, msg):
        msg = bytes(msg)
        self.sent.append(S.parse(list(msg)))
        if self.held is not None:                       # the late replies land now, before this one's
            self.q += self.held
            self.held = None
        before = len(self.q)
        if self.answer:
            self.sim.send(msg)
            while (r := self.sim.recv(0)) is not None:
                self.q.append(r)
        if self._hold:
            self.held, self.q = self.q[before:], self.q[:before]
            self._hold = False

    def recv(self, timeout=0):
        return self.q.pop(0) if self.q else None

    def ops(self):
        return [p[0] for p in self.sent]


def put(sim, a, data):
    for i, b in enumerate(data):
        sim.mem[a + i] = b


def dev(**kw):
    port = LatePort(**kw)
    return S.SR18(port, reply_timeout=0.05), port


def test_a_late_call_reply_is_not_taken_for_the_next_call():
    d, port = dev()
    port.sim.calls[0x1234] = 7
    port.sim.calls[0x5678] = 9
    port.hold()
    with pytest.raises(S.SR18Error, match="no call reply"):
        d.call(0x1234)
    assert d.stale
    assert d.call(0x5678) == 9                           # not 7, the late reply to the first call
    assert port.ops() == [S.CALL, S.PING, S.CALL]        # one ping between; the first call never sent again
    assert d.strays == 1 and not d.stale


def test_a_late_peek_reply_for_another_address_does_not_fail_the_next_peek():
    d, port = dev()
    put(port.sim, 0x1000, b"\x01\x02\x03\x04")
    put(port.sim, 0x2000, b"\x05\x06\x07\x08")
    port.hold()
    with pytest.raises(S.SR18Error, match="no peek reply"):
        d.peek(0x1000, 4)
    assert d.peek(0x2000, 4) == b"\x05\x06\x07\x08"
    assert port.ops() == [S.PEEK, S.PING, S.PEEK]
    assert d.strays == 1


def test_a_stray_peek_reply_is_skipped_and_counted_without_a_timeout():
    d, port = dev()
    put(port.sim, 0x2000, b"\x05\x06\x07\x08")
    stray = bytes(S.frame(S.PEEK | S.REPLY, [*S.v7(0x1000, 5), *S.v7(4, 2), *S.nibbles(b"\xaa" * 4)]))
    real_send = port.send

    def send(msg):                                       # a stray arrives just ahead of the real reply
        port.q.append(stray)
        real_send(msg)
    port.send = send
    assert d.peek(0x2000, 4) == b"\x05\x06\x07\x08"
    assert d.strays == 1 and port.ops() == [S.PEEK]      # no ping: no timeout happened


def test_a_late_poke_reply_for_another_address_is_a_stray():
    d, port = dev()
    port.hold()
    with pytest.raises(S.SR18Error, match="no poke reply"):
        d.poke(0x1000, b"\x01")
    d.poke(0x2000, b"\x02")
    assert port.ops() == [S.POKE, S.PING, S.POKE] and d.strays == 1


def test_a_late_error_reply_is_read_past_by_the_ping():
    d, port = dev()
    port.hold()
    with pytest.raises(S.SR18Error, match="no peek reply"):
        d.peek(0x1000, 4)
    port.held = [bytes(S.frame(S.ERROR, [S.PEEK]))]      # what comes late is an ERROR naming the peek
    put(port.sim, 0x2000, b"\x09")
    assert d.peek(0x2000, 1) == b"\x09"
    assert port.ops() == [S.PEEK, S.PING, S.PEEK] and d.strays == 1


def test_after_a_timeout_an_unanswered_ping_stops_there():
    d, port = dev()
    port.hold()
    with pytest.raises(S.SR18Error):
        d.call(0x1234)
    port.held = None                                     # that reply is lost for good
    port.answer = False                                  # and the unit answers nothing now
    with pytest.raises(S.SR18Error, match="did not answer the ping"):
        d.call(0x1234)
    assert port.ops() == [S.CALL, S.PING]               # the call is not sent again
    port.answer = True
    assert d.call(0x1234) == 0
    assert port.ops() == [S.CALL, S.PING, S.PING, S.CALL] and not d.stale


def test_ping_state_after_a_timeout_takes_only_its_own_reply():
    d, port = dev()
    port.hold()
    with pytest.raises(S.SR18Error):
        d.peek(0x1000, 4)
    port.held = [bytes(S.frame(S.ERROR, [S.PEEK]))]
    assert d.ping_state() == ("ok", (S.FakeSR18.MON_VER, S.FakeSR18.MON_SIG))   # the late ERROR is skipped
    assert not d.stale and d.strays == 1
    assert port.ops() == [S.PEEK, S.PING]


def test_without_a_timeout_an_error_reply_still_refuses():
    d, port = dev()
    port.held = [bytes(S.frame(S.ERROR, [S.PEEK]))]      # arrives with the next request, no timeout before it
    with pytest.raises(S.MonitorRefused):
        d.peek(0x1000, 1)


def test_no_timeout_no_extra_frames():
    d, port = dev()
    d.ping_state()
    d.peek(0x1000, 100)
    d.poke(0x1000, bytes(60))
    d.call(0x1234)
    assert port.ops() == [S.PING, S.PEEK, S.PEEK, S.PEEK, S.POKE, S.POKE, S.CALL] and d.strays == 0
