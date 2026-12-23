"""sr18_keys: panel keys through the idle key bytes, against the wire-level simulated unit (no writer, no call)."""
import pytest

from jtxremote.core import cli
from jtxremote.devices import sr18 as S
from jtxremote.devices import sr18_keys as K
from jtxremote.devices import sr18_sim as M
from jtxremote.devices import sr18_writer as W

BOOT_IDLE = bytes([0xFF] * 6 + [M.FOOTSWITCH_AT_BOOT, 0])


def unit(**kw):
    sim = M.SimSR18(**kw)
    d = S.SR18(sim, reply_timeout=0.2)
    return d, sim, d.virtual_keys(clock=sim.clock)


def idle(sim):
    return bytes(sim.ram[K.IDLE:K.IDLE + 8])


def test_key_table_and_bits():
    assert len(K.KEYS) == 48 and sorted(K.KEYS.values()) == list(range(1, 49))
    assert W.KEYS is K.KEYS and W.REFUSED_KEYS == {9}
    assert K.where(48) == (5, 7) and K.where(43) == (5, 2) and K.where(19) == (2, 2) and K.where(20) == (2, 3)
    assert K.where(1) == (0, 0) and K.where(42) == (5, 1)
    assert K.AUTO_REPEAT == {8, 16, 26, 34} and K.VIRTUAL_TESTED == {43, 48}
    assert K.held_keys(bytes([0xFF] * 5 + [0x7B, 0, 0])) == [43, 48]
    assert K.IDLE == 0x42EF3C and K.BITMAP == 0x42EF44 and K.REPORTED == 0x42EF4C and K.MUTES == 0x42EF00
    for bad in (9, "RECSET", 0, 49, 50, 9 + 0x100, -247, 9.0, True, "9", "nokey", "__class__"):
        with pytest.raises(K.KeyRefused):
            K.code_of(bad)


def test_mute_held_gives_the_real_held_bit():
    d, sim, vk = unit()
    vk.key_down("MUTE")
    assert idle(sim)[5] == 0x7F and sim.ram[K.BITMAP + 5] == 0x80 and (48, "down") in sim.key_events
    vk.key_up("MUTE")
    sim.settle()
    assert idle(sim) == BOOT_IDLE and sim.ram[K.BITMAP + 5] == 0 and sim.key_events[-1] == (48, "up")
    assert not sim.fn_calls and not sim.violations


def test_mute_drum_toggles_the_drum_mute_and_drum_alone_selects_the_layer():
    d, sim, vk = unit(record=True)
    vk.chord("MUTE", "DRUM")
    sim.settle()
    assert vk.mutes() == b"\x01\x00\x00" and sim.ram[S.SETUP_BASE] == 0
    assert sim.key_events == [(48, "down"), (43, "down"), (43, "up"), (48, "up")]
    with vk.holding("MUTE"):
        vk.press("BASS")
        assert idle(sim)[5] == 0x7F                                        # BASS let go, MUTE still held
    sim.settle()
    assert vk.mutes() == b"\x01\x00\x01"
    vk.press("PERC")                                                       # no MUTE: the layer is selected
    sim.settle()
    assert vk.mutes() == b"\x01\x00\x01" and sim.ram[S.SETUP_BASE] == 1
    vk.chord("MUTE", "DRUM")
    sim.settle()
    assert vk.mutes() == b"\x00\x00\x01" and idle(sim) == BOOT_IDLE and not sim.violations
    # only peeks and pokes of the idle bytes went out: no call, no writer
    sent = [S.parse(m) for way, m in sim.transcript if way == "in"]
    assert {op for op, _ in sent} == {S.PEEK, S.POKE}
    assert {S.from_v7(pl[0:5]) for op, pl in sent if op == S.POKE} == {K.IDLE + 5}


def test_keys_in_one_row_share_its_byte():
    d, sim, vk = unit()
    vk.key_down("MUTE")
    vk.key_down("TAP")
    assert idle(sim)[5] == 0x7F & 0xFD and sim.ram[K.BITMAP + 5] == 0x82
    vk.key_up("MUTE")
    assert idle(sim)[5] == 0xFD
    vk.release_all()
    sim.settle()
    assert idle(sim) == BOOT_IDLE and not vk.held and not sim.violations


def test_restores_from_the_read_not_ff():
    """The footswitch byte and byte 7 are as read; a row is put back to what was read."""
    sim = M.SimSR18()
    sim.ram[K.IDLE + 6] = sim.ram[K.RAW + 6] = 0x02
    d = S.SR18(sim, reply_timeout=0.2)
    vk = d.virtual_keys(clock=sim.clock)
    vk.chord("MUTE", "DRUM")
    assert vk.idle == bytes([0xFF] * 6 + [2, 0]) and idle(sim)[6] == 0x02
    assert idle(sim) == bytes([0xFF] * 6 + [2, 0])


def test_a_stuck_key_refuses_and_clear_stuck_puts_the_boot_value_back():
    d, sim, vk = unit()
    sim.ram[K.IDLE + 5] = 0x7F                                             # an earlier run left MUTE held
    with pytest.raises(K.StuckKey, match="MUTE") as e:
        vk.press("DRUM")
    assert e.value.keys == (48,) and idle(sim)[5] == 0x7F and not sim.poked
    assert vk.clear_stuck() == [48] and idle(sim) == BOOT_IDLE
    vk.press("DRUM")
    assert not sim.violations


def test_nothing_stays_flipped_on_any_path():
    d, sim, vk = unit()
    with pytest.raises(RuntimeError, match="boom"):
        with vk:
            vk.key_down("MUTE")
            vk.key_down("PLAY")
            raise RuntimeError("boom")
    assert idle(sim) == BOOT_IDLE and not vk.held
    with pytest.raises(RuntimeError, match="body"):
        with vk.holding("MUTE", "TAP"):
            raise RuntimeError("body")
    assert idle(sim) == BOOT_IDLE and not vk.held

    # a poke that fails part-way through a chord: everything flipped is put back
    real = d.poke
    calls = []

    def flaky(addr, data):
        calls.append(data)
        if len(calls) == 2:
            real(addr, data)                                               # stored, but its reply "lost"
            raise S.SR18Error("no poke reply")
        real(addr, data)

    d.poke = flaky
    with pytest.raises(S.SR18Error, match="no poke reply"):
        vk.chord("MUTE", "DRUM")
    d.poke = real
    sim.settle()
    assert idle(sim) == BOOT_IDLE and not vk.held and not sim.violations


def test_the_unit_not_seeing_the_key_raises_and_restores(monkeypatch):
    d, sim, vk = unit()
    monkeypatch.setattr(sim, "_scan", lambda: None)                        # a unit whose main loop never ran
    with pytest.raises(S.SR18Error, match="held bitmap"):
        vk.press("MUTE")
    assert idle(sim) == BOOT_IDLE and not vk.held


def test_play_and_stop_behave_as_on_the_unit():
    d, sim, vk = unit()
    vk.press("PLAY")
    assert sim.running()
    vk.press("PLAY")                                                       # PLAY (PAUSE) again: paused
    assert not sim.running()
    vk.press("PLAY")
    vk.press("STOP")                                                       # STOP tests no held bit
    assert not sim.running()
    vk.press("STOP")
    assert not sim.running() and not sim.violations


def test_rec_acts_only_with_its_own_bit():
    d, sim, vk = unit()
    W.load_writer(d)
    W.op(d, W.OP_CALL, W.BROADCAST, W.KEY_DOWN, K.KEYS["REC"])             # a posted event: no bit, nothing
    W.op(d, W.OP_CALL, W.BROADCAST, W.KEY_UP, K.KEYS["REC"])
    assert not sim.rec_ready
    vk.press("REC")
    assert sim.rec_ready


def test_auto_repeat_keys_and_tap_tempo():
    d, sim, vk = unit()
    for bad in (lambda: vk.key_down("INC"), lambda: vk.press("DEC", hold=0.5),
                lambda: vk.chord("PAGE_RIGHT", "TAP")):
        with pytest.raises(K.KeyRefused, match="auto-repeat"):
            bad()
    assert not sim.poked
    with vk.holding("TAP"):
        vk.press("INC")
        vk.press("INC")
        vk.press("DEC", hold=K.REPEAT_SAFE)                                # at the limit: still one press
    sim.settle()
    assert sim.tempo == 121
    n = len(sim.key_events)
    vk.press("INC", hold=0.65, repeat=True)                                # asked for: it repeats
    sim.settle()
    assert [e for e in sim.key_events[n:] if e == (16, "down")] == [(16, "down")] * 4
    assert idle(sim) == BOOT_IDLE and not sim.violations


def test_the_sim_holds_the_host_to_the_rules():
    d, sim, vk = unit()
    for addr in (K.BITMAP + 5, K.REPORTED, K.RAW + 2, K.IDLE + 6):
        with pytest.raises(M.SimRuleBroken):
            d.poke(addr, b"\x00")
    d, sim, vk = unit()
    d.poke(K.IDLE + 5, b"\x7f")
    with pytest.raises(M.SimRuleBroken, match="after a key went down"):
        d.poke(K.IDLE + 5, b"\xff")                                        # no wait after the flip
    d, sim, vk = unit()
    d.poke(K.IDLE + 5, b"\x7f")
    sim.settle(0.02)
    d.poke(K.IDLE + 5, b"\xff")
    with pytest.raises(M.SimRuleBroken, match="after a key went up"):
        d.poke(K.IDLE + 2, b"\xfb")                                        # no wait after the restore
    d, sim, vk = unit()
    for _ in range(10):                                                    # idle pokes need no call between
        vk.press("NUM1")
    assert not sim.violations


def test_finger_and_posted_events_share_the_handler():
    d, sim, vk = unit()
    sim.finger("MUTE")
    sim.settle(0.01)
    vk.press("DRUM")                                                       # a finger on MUTE, DRUM from the host
    sim.finger("MUTE", down=False)
    sim.settle()
    assert vk.mutes() == b"\x01\x00\x00"


def test_panel_routes_keys_through_the_idle_bytes(monkeypatch):
    d, sim, _ = unit()
    monkeypatch.setattr(W, "time", sim.clock)
    p = W.Panel(d)
    p.chord("MUTE", "DRUM")
    sim.settle()
    assert sim.ram[K.MUTES] == 1 and not p.loaded and not sim.fn_calls
    with pytest.raises(W.WriteError):
        p.chord("MUTE", "RECSET")
    p.stop()                                                               # the transport loads the writer
    assert p.loaded


def _cli(d, *argv):
    out = []
    try:
        rc = cli.main(["sr18", *argv], device=d, out=out.append)
    except SystemExit as e:
        return f"exit: {e.code}", out
    return rc, out


def test_cli_press_and_chord(monkeypatch):
    d, sim, _ = unit()
    monkeypatch.setattr(W, "time", sim.clock)
    rc, out = _cli(d, "press", "PLAY")
    assert rc == 0 and sim.running() and "running" in out[-1]
    rc, out = _cli(d, "press", "20")
    assert rc == 0 and not sim.running()
    rc, out = _cli(d, "chord", "MUTE", "DRUM")
    assert rc == 0 and "mutes (drum perc bass) 1 0 0 (were 0 0 0)" in out[0] and len(out) == 1
    rc, out = _cli(d, "chord", "TAP", "PAD1")
    assert rc == 0 and "untested on a unit through the idle bytes: TAP, PAD1" in out[-1]
    rc, out = _cli(d, "press", "RECSET")
    assert str(rc).startswith("exit: not sent") and "frozen" in rc
    rc, out = _cli(d, "chord", "MUTE")
    assert str(rc).startswith("exit: usage")
    sim.ram[K.IDLE + 5] = 0x7F
    rc, out = _cli(d, "press", "DRUM")
    assert str(rc).startswith("exit: not sent") and "MUTE" in rc
    rc, out = _cli(d, "release-keys")
    assert rc == 0 and out == ["let go: MUTE"] and idle(sim) == BOOT_IDLE
    assert not sim.fn_calls and not sim.violations


def test_a_failed_check_peek_lets_the_key_go():
    d, sim, vk = unit()
    real = d.peek

    def flaky(addr, n):
        if addr == K.BITMAP + 5:
            raise S.SR18Error("no peek reply")
        return real(addr, n)

    d.peek = flaky
    with pytest.raises(S.SR18Error, match="no peek reply"):
        vk.chord("MUTE", "DRUM")
    d.peek = real
    sim.settle()
    assert idle(sim) == BOOT_IDLE and not vk.held and not sim.violations


@pytest.mark.parametrize("order", [("MUTE", "TAP", "DRUM"), ("DRUM", "MUTE", "TAP"), ("TAP", "DRUM", "MUTE")])
def test_three_keys_in_one_row_let_go_in_any_order(order):
    d, sim, vk = unit()
    for k in ("MUTE", "TAP", "DRUM"):
        vk.key_down(k)
    assert idle(sim)[5] == 0xFF & ~0x80 & ~0x02 & ~0x04
    left = {"MUTE", "TAP", "DRUM"}
    for k in order:
        vk.key_up(k)
        left.discard(k)
        want = 0xFF
        for o in left:
            want &= ~(1 << K.where(K.KEYS[o])[1]) & 0xFF
        assert idle(sim)[5] == want
    sim.settle()
    assert idle(sim) == BOOT_IDLE and not vk.held and not sim.violations


def test_a_lost_flip_reply_and_a_failed_restore_are_not_forgotten():
    # the flip lands but its reply is lost, and the restore right after fails too: the key stays counted as held,
    # so press tries again at once, and release_all after that
    d, sim, vk = unit()
    real = d.poke
    n = [0]

    def flaky(addr, data):
        n[0] += 1
        if n[0] == 1:
            real(addr, data)
            raise S.SR18Error("no poke reply")
        if n[0] in (2, 3, 4):                                              # the restore, then press's two
            raise S.SR18Error("unit silent")                               # (not stored)
        real(addr, data)

    d.poke = flaky
    with pytest.raises(S.SR18Error):
        vk.press("MUTE")
    assert idle(sim)[5] == 0x7F and 48 in vk.held                          # still flipped, and still counted
    vk.release_all()
    sim.settle()
    assert idle(sim) == BOOT_IDLE and not vk.held


def test_an_auto_repeat_key_is_not_held_into_its_repeat_by_a_lost_reply():
    d, sim, vk = unit()
    d.reply_timeout = 1.0
    seen = []
    real_peek, real_poke = d.peek, d.poke

    def peek(addr, n):
        if K.BITMAP <= addr < K.BITMAP + 8:
            seen.append(addr)
        return real_peek(addr, n)

    def poke(addr, data):
        seen.append(d.reply_timeout)
        return real_poke(addr, data)

    d.peek, d.poke = peek, poke
    with vk.holding("TAP"):
        vk.press("INC")
    sim.settle()
    assert sim.tempo == 121 and [e for e in sim.key_events if e[0] == 16] == [(16, "down"), (16, "up")]
    assert seen == [1.0, K.BITMAP + 5, K.QUICK_REPLY, K.QUICK_REPLY, 1.0]  # no bitmap read while INC is down
    assert d.reply_timeout == 1.0 and idle(sim) == BOOT_IDLE


def test_release_all_keeps_going_past_an_interrupt():
    d, sim, vk = unit()
    vk.key_down("MUTE")
    vk.key_down("PLAY")
    real = d.poke
    n = [0]

    def poke(addr, data):
        n[0] += 1
        if n[0] == 1:
            raise KeyboardInterrupt
        real(addr, data)

    d.poke = poke
    with pytest.raises(KeyboardInterrupt):
        vk.release_all()
    assert list(vk.held) == [K.KEYS["PLAY"]]                               # PLAY (last held) was tried first
    assert idle(sim)[5] == 0xFF and idle(sim)[2] == 0xFB
    d.poke = real
    vk.release_all()
    assert idle(sim) == BOOT_IDLE
