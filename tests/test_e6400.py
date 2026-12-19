"""jtx-remote E6400 plugin: the panel + monitor codec, the driver against FakeE64, the firmware patcher, and the
CLI dispatch."""
import os

import pytest

from jtxremote.core import cli
from jtxremote.devices import e6400 as E
from jtxremote.firmware import eos_4_63 as fw


def no_sleep(monkeypatch):
    monkeypatch.setattr(E.time, "sleep", lambda *a, **k: None)


# ---- codec ---------------------------------------------------------------------------------------------------
def test_numbers_and_nibbles():
    assert E.u14(0x3FFF) == [0x7F, 0x7F]
    assert E.v7(0x010600, 5) == [0x00, 0x0C, 0x04, 0x00, 0x00]
    assert E.from7(E.v7(0xF4C5B8, 5)) == 0xF4C5B8
    assert E.nibbles(bytes([0xAB, 0x5C])) == [0xA, 0xB, 0x5, 0xC]
    assert E.from_nibbles(E.nibbles(bytes(range(40)))) == bytes(range(40))


def test_message_forms_and_parse():
    m = E.mon_peek(0, 0xF4C5B8, 4)
    assert m[:6] == [0xF0, 0x18, 0x21, 0x00, 0x55, 0x60] and m[-1] == 0xF7
    assert E.mon_reply([0xF0, 0x18, 0x21, 0, 0x55, 0x60, 0x40, 1, 0xF7], 0) == (0x00, [1])
    assert E.mon_reply([0xF0, 0x18, 0x21, 0, 0x55, 0x60, 0x7F, 2, 0xF7], 0) == (0x7F, [2])
    assert E.mon_reply([0xF0, 0x7E, 0, 0xF7], 0) is None
    assert E.is_panel(E.panel(0, 0, E.PANEL_SCREEN), E.PANEL_SCREEN)


def test_key_map():
    assert E.KEYS["master"] == 92 and E.KEYS["f1"] == 98 and E.KEYS["5"] == 120
    assert E.key_code("master") == 92 and E.key_code("0x5c") == 0x5c and E.key_code(92) == 92
    assert "master" in E.key_names() and "sample_manage" in E.key_names()
    with pytest.raises(KeyError):
        E.key_code("nope")


def test_screen_round_trip():
    rows = [[0] * 240 for _ in range(64)]
    rows[0][0] = rows[63][239] = 1
    assert E.decode_screen(E.encode_screen(rows)) == rows


# ---- driver over the sim -------------------------------------------------------------------------------------
def dev(os="4.63"):
    sim = E.FakeE64(os=os)
    return E.E6400(sim, timeout=0.3, key_gap=0), sim


def test_peek_poke_round_trip_and_pagination():
    d, _ = dev()
    data = bytes((i * 7) & 0xFF for i in range(130))     # > MON_MAX_PEEK (120) and > one poke
    d.poke(0xF80000, data)
    assert d.peek(0xF80000, 130) == data


def test_poke_refuses_out_of_range():
    d, _ = dev()
    with pytest.raises(E.E6400Error):
        d.poke(0x100000, b"\x00")                        # below the poke floor (0x200000)


def test_ping_true_on_463_false_on_462():
    d63, _ = dev("4.63")
    assert d63.ping() is True
    d62, _ = dev("4.62")
    assert d62.ping() is False


def test_call_returns_d0():
    d, sim = dev()
    sim.calls[0x012E440] = lambda body, ln: 0x1234
    assert d.call(0x012E440) == 0x1234


def test_press_sends_down_then_up(monkeypatch):
    no_sleep(monkeypatch)
    d, sim = dev()
    sent = []
    sim_send = sim.send
    monkeypatch.setattr(sim, "send", lambda m: (sent.append(list(m)), sim_send(m))[1])
    d.press("master")
    assert len(sent) == 2
    assert sent[0][:6] == [0xF0, 0x18, 0x7F, 0, 0, E.PANEL_KEY] and sent[0][8] == 1
    assert sent[1][8] == 0 and sent[0][6] == 92


def test_read_screen_opens_a_session():
    d, sim = dev()
    sim.screen[0][0] = 1
    rows = d.read_screen()
    assert sim.session_open and len(rows) == 64 and len(rows[0]) == 240 and rows[0][0] == 1
    assert "▘" in d.screen_text(rows) or "▀" in d.screen_text(rows)   # the lit top-left pixel


def test_format_event_names_the_key_and_direction():
    d = E.E6400(None)
    assert d.format_event(92, 1) == "key=0x5c master down"
    assert d.format_event(89, 0) == "key=0x59 sample_manage up"


def test_call_accepts_a_timeout():
    d, sim = dev()
    sim.calls[0x012E440] = lambda body, ln: 7
    assert d.call(0x012E440, timeout=0.3) == 7


def test_capture_keys_reads_the_units_own_presses():
    class Pressing(E.FakeE64):
        def recv(self, timeout=0):
            if self.session_open and not getattr(self, "_done", False):
                self._done = True
                self.press_physical(89, 1)
            return super().recv(timeout)
    d = E.E6400(Pressing(), timeout=0.2)
    assert d.capture_keys(0.1) == [(89, 1)]


# ---- draw to the LCD (PEPtalk graphics command 0x30) ---------------------------------------------------------
def test_draw_rect_wire_bytes_match_the_unit():
    # the exact fill proven on our unit (EOS 4.63): canvas 1, mode 2 (DRAW_FILL), (80,20)-(160,44).
    d, _ = dev()
    d.draw_rect(80, 20, 160, 44, fill=True)
    assert list(d.log[-1]) == [0xF0, 0x18, 0x7F, 0, 0, 0x30, *E.u14(0x03),
                               *E.u14(1), *E.u14(2), *E.u14(80), *E.u14(20), *E.u14(160), *E.u14(44), 0xF7]


def test_draw_rect_fills_canvas_1_only():
    d, sim = dev()
    d.draw_rect(10, 20, 40, 30, fill=True, canvas=1)
    assert sim.screen[20][10] == 1 and sim.screen[30][40] == 1 and sim.screen[25][25] == 1
    before = [row[:] for row in sim.screen]
    d.draw_rect(100, 5, 110, 15, fill=True, canvas=2)       # not a live canvas
    assert sim.screen == before


def test_draw_rect_outline_is_border_only():
    d, sim = dev()
    d.draw_rect(10, 10, 20, 20, fill=False)
    assert sim.screen[10][15] == sim.screen[20][15] == 1    # top/bottom edges
    assert sim.screen[15][10] == sim.screen[15][20] == 1    # left/right edges
    assert sim.screen[15][15] == 0                          # interior untouched


def test_draw_text_renders_and_uses_no_font_command():
    d, sim = dev()
    d.draw_text(70, 28, "JTX")
    body = d.log[-1]
    assert list(body[5:8]) == [0x30, *E.u14(0x0C)]          # 0x0C string, with no preceding 0x0B font set
    assert list(body[-3:]) == [*E.u14(0), 0xF7]             # NUL-terminated
    assert sim.screen[30][80] == 1                          # the glyph block landed on canvas 1


def test_draw_bitmap_blits_16x16_and_rejects_bad_size():
    d, sim = dev()
    d.draw_bitmap(100, 20, bytes([0xFF] * 32))             # 16x16 all-on
    assert all(sim.screen[20 + r][100 + c] == 1 for r in range(16) for c in range(16))
    with pytest.raises(E.E6400Error):
        d.draw_bitmap(0, 0, bytes([0xFF] * 10))


def test_clear_screen_erases_the_lcd():
    d, sim = dev()
    for row in sim.screen:
        for x in range(E.FakeE64.SCREEN_W):
            row[x] = 1
    d.clear_screen()
    assert not any(px for row in sim.screen for px in row)


def test_draw_lock_brackets_the_draw():
    d, _ = dev()
    d.draw_rect(0, 0, 5, 5, lock=True)
    forms = [list(m[5:8]) for m in d.log if len(m) > 7 and m[5] in (0x30,)]
    assert forms[0] == [0x30, *E.u14(0x10)]                 # lock first
    assert forms[1] == [0x30, *E.u14(0x03)]                 # then the rectangle
    assert forms[-1] == [0x30, *E.u14(0x10)]                # unlock last


def test_cli_draw_rect_shows_through_the_sim():
    d, sim = dev()
    lines, out = collect()
    assert cli.main(["e6400", "draw", "rect", "10", "20", "40", "30"], device=d, out=out) == 0
    assert "filled rectangle" in lines[0]
    assert sim.screen[25][25] == 1
    assert d._session_open is False                          # the CLI closed the session it opened


def test_cli_draw_on_dead_canvas_warns():
    d, _ = dev()
    lines, out = collect()
    assert cli.main(["e6400", "draw", "clear", "--canvas", "2"], device=d, out=out) == 0
    assert any("nothing visible" in ln for ln in lines)


# ---- firmware ------------------------------------------------------------------------------------------------
def test_firmware_constants_and_refusal():
    assert len(fw.REGION) == 0x200 and len(fw.PATCHES) == 8
    assert fw.PATCHES[0] == (0x010004, b"EOS v4.63")
    with pytest.raises(fw.FirmwareError):
        fw.build_image(b"\x00" * (fw.SPAN + 16))         # right length, wrong bytes


def test_firmware_checksum_is_32_bit():
    img = bytearray(0x1000)
    img[0x1C:0x20] = (1).to_bytes(4, "big")              # one sector
    img[0x400:0x404] = (0x12345678).to_bytes(4, "big")
    assert fw._checksum(img) == 0x12345678


@pytest.mark.skipif(not os.environ.get("JTX_EOS462_IMG"),
                    reason="set JTX_EOS462_IMG to a stock eos462update.img to test the full build")
def test_firmware_reproduces_the_image():
    import hashlib
    with open(os.environ["JTX_EOS462_IMG"], "rb") as f:
        stock = f.read()
    img = fw.build_image(stock)
    assert hashlib.sha256(img[:fw.SPAN]).hexdigest() == fw.RESULT_SHA256
    if len(stock) == 1474560:
        assert hashlib.sha256(img).hexdigest() == fw.WHOLE_RESULT_SHA256


# ---- CLI -----------------------------------------------------------------------------------------------------
def collect():
    lines = []
    return lines, lambda *a: lines.append(" ".join(str(x) for x in a))


def test_cli_dispatch_against_the_sim():
    d, _ = dev()
    lines, out = collect()
    assert cli.main(["e6400", "ping"], device=d, out=out) == 0
    assert lines == ["answering"]
    d.poke(0xF80000, bytes([0xDE, 0xAD, 0xBE, 0xEF]))
    lines, out = collect()
    assert cli.main(["e6400", "peek", "0xf80000", "4"], device=d, out=out) == 0
    assert lines == ["de ad be ef"]


def test_cli_keys_and_flash_help_need_no_port():
    d = E.E6400(None)
    lines, out = collect()
    assert cli.main(["e6400", "keys"], device=d, out=out) == 0
    assert "master" in lines[0]
    lines, out = collect()
    assert cli.main(["e6400", "flash-help"], device=d, out=out) == 0
    assert "floppy" in lines[0]


def test_cli_chord_is_unsupported():
    d, _ = dev()
    _, out = collect()
    assert cli.main(["e6400", "chord", "master", "f1"], device=d, out=out) == 2


def test_cli_read_screen_closes_the_panel_session():
    d, sim = dev()
    _, out = collect()
    assert cli.main(["e6400", "read-screen"], device=d, out=out) == 0
    assert d._session_open is False and sim.session_open is False   # the CLI sent PANEL_CLOSE
