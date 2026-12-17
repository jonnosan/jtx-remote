"""jtx-remote Orbit 9090 plugin: the front-panel SysEx, the driver against FakeOrbit, and CLI dispatch."""
from jtxremote.core import cli
from jtxremote.devices import orbit9090 as O


# ---- protocol ------------------------------------------------------------------------------------------------
def test_protocol():
    assert O.screen_request(0) == [0xF0, 0x18, 0x0A, 0, 0x17, 0xF7]
    assert O.switch_press(4, 0) == [0xF0, 0x18, 0x0A, 0, 0x19, 4, 0xF7]
    sim = O.FakeOrbit()
    sim.send(bytes(O.screen_request(0)))
    s = O.parse_screen(sim.recv(), 0)
    assert s["lines"] == ["FILTER      pri ", "Fc:127   Q: 4   "]
    assert s["cursor"] == 0 and s["leds"]["edit"] is True
    assert O.parse_screen([0xF0, 0x7E, 0x00, 0xF7], 0) is None


# ---- driver over the sim -------------------------------------------------------------------------------------
def dev():
    return O.Orbit9090(O.FakeOrbit(), reply_timeout=0.3)


def test_keys():
    assert dev().keys() == ["master", "edit", "enter", "down", "cursor", "up"]


def test_cursor_steps_fields():
    d = dev()
    assert d.read_screen()["cursor"] == 0            # on the title
    d.press("cursor")
    assert d.read_screen()["cursor"] == 19           # FILTER field 1 (Fc)


def test_wheel_on_title_changes_page():
    d = dev()
    d.press("up")                                    # cursor on the title -> next page
    assert d.read_screen()["lines"][0] == "VOLUME          "


def test_wheel_changes_a_value():
    d = dev()
    d.press("cursor"); d.press("cursor")             # to Q (field 2)
    d.press("up")
    assert "Q: 5" in d.read_screen()["lines"][1]


def test_mode_leds():
    d = dev()
    d.press("master")
    leds = d.read_screen()["leds"]
    assert leds["master"] is True and leds["edit"] is False


def test_screen_text_renders_a_box():
    text = dev().screen_text(dev().read_screen())
    assert "FILTER" in text and text.startswith("+----")


def test_chord_and_map_unsupported():
    import pytest
    d = dev()
    with pytest.raises(NotImplementedError):
        d.chord("master", "edit")
    with pytest.raises(NotImplementedError):
        d.capture_keys(0.01)


# ---- CLI -----------------------------------------------------------------------------------------------------
def collect():
    lines = []
    return lines, lambda *a: lines.append(" ".join(str(x) for x in a))


def test_cli_orbit():
    lines, out = collect()
    assert cli.main(["orbit9090", "keys"], device=O.Orbit9090(None), out=out) == 0
    assert "master" in lines[0]

    lines, out = collect()
    assert cli.main(["orbit9090", "read-screen"], device=dev(), out=out) == 0
    assert "FILTER" in lines[0]

    lines, out = collect()
    assert cli.main(["orbit9090", "press", "cursor"], device=dev(), out=out) == 0
    assert lines == ["ok"]

    lines, out = collect()                           # map isn't supported on the Orbit
    assert cli.main(["orbit9090", "map"], device=dev(), out=out) == 2
    assert "does not support" in lines[0]
