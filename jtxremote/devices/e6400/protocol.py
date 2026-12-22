"""E-mu E6400 (EOS 4.62/4.63) protocol: the editor SysEx message forms, command codes and parameter ids, the
remote panel (product 0x7F), the screen codec, and the EOS 4.63 memory monitor — all in the unit's own terms, with
no I/O. The driver (`driver.py`) and the sim build and read their messages with this.

The remote panel is E-mu's "PEPtalk"; it, the editor extras and the monitor are documented, with prior art
credited, at https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400. Messages are lists of ints
(`bytes(...)` them for a port that wants bytes).
"""

def u14(v):
    """A 14-bit value as two 7-bit bytes, low byte first (E-mu's form)."""
    v &= 0x3FFF
    return [v & 0x7F, v >> 7]


def s14(lo, hi):
    """A signed 14-bit value from two 7-bit bytes, low byte first."""
    v = lo | hi << 7
    return v - 0x4000 if v & 0x2000 else v


EMU, EDITOR, PANEL = 0x18, 0x21, 0x7F       # maker; the two "products": the editor protocol, the remote panel


# ---- message forms
def editor(device, *body):
    """An editor message: `F0 18 21 dd 55 <body> F7`."""
    return [0xF0, EMU, EDITOR, device, 0x55, *body, 0xF7]


def is_editor(m, device, cmd=None):
    """Is m an editor message of this unit (and, with cmd, that command)?"""
    m = list(m[:6])
    return m[:5] == [0xF0, EMU, EDITOR, device, 0x55] and (cmd is None or m[5:6] == [cmd])


def param_set(device, pid, value):
    """Parameter Value Edit: set parameter pid (the last byte, 7F, says "ignore the checksum")."""
    return editor(device, C_PARAM, 0x02, *u14(pid), *u14(value), 0x7F)


def param_request(device, pid):
    """Ask for parameter pid; the unit answers in the form of `param_set`."""
    return editor(device, C_PARAM_REQUEST, 0x01, *u14(pid), 0x7F)


def param_value(m, device, pid):
    """The value in m if m is the unit's answer for parameter pid, else None."""
    if is_editor(m, device, C_PARAM) and len(m) > 10 and (m[7] | m[8] << 7) == pid:
        return s14(m[9], m[10])
    return None


# The remote panel ("product" 7F): `F0 18 7F device session command ... F7`. Commands: 10 open (answered
# `... 7F 11 00 08`), 11 close, 40 a key (code as 14 bits, then 1 press / 0 release), 51 the screen (answered with 50,
# 2,212 bytes). Key codes read on the unit, 11 to 13 Dec 2026.
K_SAMPLE_MANAGE, K_MASTER, K_EXIT = 89, 92, 94
K_F = {1: 98, 2: 100, 3: 102, 4: 104, 5: 106, 6: 108}
K_UP, K_RIGHT, K_DOWN, K_DEC, K_INC = 110, 112, 113, 114, 115
PANEL_OPEN, PANEL_CLOSE, PANEL_KEY, PANEL_SCREEN_REPLY, PANEL_SCREEN = 0x10, 0x11, 0x40, 0x50, 0x51


def panel(device, session, *body):
    """A remote-panel message."""
    return [0xF0, EMU, PANEL, device, session, *body, 0xF7]


def mmc(device, cmd):
    """A MIDI Machine Control command for the unit's sequencer (it goes through the same queue as the SysEx)."""
    return [0xF0, 0x7F, device, 0x06, cmd, 0xF7]


MMC_STOP, MMC_PLAY, MMC_RECORD, MMC_RECORD_EXIT = 0x01, 0x02, 0x06, 0x07


# ---- PEPtalk "Graphics Command" (0x30): draw to the LCD through the firmware canvas API.
# Body form: `0x30 <sub-command> <args…>`, the sub-command and every argument a 14-bit value (u14, low byte first).
# Most sub-commands take a leading canvas id; the live 240x64 LCD is canvas 1 (0 and 2-4 draw nothing visible). A
# draw is transient screen state — it stays until the OS repaints the LCD. Confirmed on a unit (EOS 4.63,
# 19 Dec 2026): fill/outline rectangle (0x03), string (0x0C, in the default font), inline 16x16/32x32 bitmaps
# (0x16/0x07). The fuller sub-command set is from Ray Bellis's updated SMDIPepTalk spec; see the public write-up
# https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400 ("Graphics commands").
GFX = 0x30
GFX_RECT, GFX_STRING, GFX_LOCK, GFX_NEW_CANVAS = 0x03, 0x0C, 0x10, 0x11
GFX_BITMAP16, GFX_BITMAP32 = 0x16, 0x07          # inline 1-bpp bitmaps: 16x16 (32 bytes) / 32x32 (128 bytes)
DRAW_ERASE, DRAW_PEN, DRAW_FILL = 0, 1, 2        # rectangle mode: erase (background) / outline (pen) / fill
LIVE_CANVAS = 1                                  # the only canvas (of 0-4) shown on the LCD
SCREEN_W, SCREEN_H = 240, 64
BITMAP_BYTES = {GFX_BITMAP16: 32, GFX_BITMAP32: 128}


def gfx(cmd, *params):
    """A 0x30 graphics-command body (`0x30 cmd params…`), the command word then each param as a 14-bit value."""
    body = [GFX, *u14(cmd)]
    for v in params:
        body += u14(v)
    return body


def gfx_rect(canvas, mode, x0, y0, x1, y1):
    """A rectangle on `canvas`: mode DRAW_ERASE / DRAW_PEN (outline) / DRAW_FILL, corners (x0,y0)-(x1,y1)."""
    return gfx(GFX_RECT, canvas, mode, x0, y0, x1, y1)


def gfx_string(canvas, x, y, text):
    """A NUL-terminated string at (x,y) on `canvas`, in the canvas's current (default) font."""
    body = [GFX, *u14(GFX_STRING), *u14(canvas), *u14(x), *u14(y)]
    for ch in str(text):
        body += u14(ord(ch))
    return body + u14(0)


def gfx_bitmap(canvas, x, y, data):
    """An inline 16x16 (32 bytes) or 32x32 (128 bytes) 1-bpp bitmap at (x,y) on `canvas`, bits MSB-first, by row."""
    side_cmd = {32: GFX_BITMAP16, 128: GFX_BITMAP32}.get(len(data))
    if side_cmd is None:
        raise E6400Error(f"a bitmap is 32 bytes (16x16) or 128 bytes (32x32), not {len(data)}")
    body = [GFX, *u14(side_cmd), *u14(canvas), *u14(x), *u14(y), *u14(0)]       # 0 = inline data follows
    for b in data:
        body += u14(b & 0xFF)
    return body


def gfx_lock(screen, lock):
    """Lock (lock=True) or unlock a screen for a tear-free multi-command update. Optional for a single draw."""
    return gfx(GFX_LOCK, screen, 1 if lock else 0)


# ---- editor commands (the byte after 55)
C_PARAM, C_PARAM_REQUEST = 0x01, 0x02
C_PRESET_NAME, C_SAMPLE_NAME = 0x05, 0x09   # `cmd nL nH <16 ASCII>`; cmd + 1 asks for it, answered in this form
C_NEW_VOICE = 0x20                          # `20 presetL presetH`: the new voice is the preset's last
C_NEW_ZONE = 0x30                           # `30 presetL presetH voiceL voiceH`
C_COPY_PRESET = 0x70                        # `70 srcL srcH dstL dstH`
C_ERASE_BANK = 0x74                         # leaves P000 with one default voice

# ---- parameter ids
P_PRESET, P_VOICE, P_ZONE = 223, 225, 226   # the selection: what the preset, voice and zone ids below act on
PRESET_PARAMS = {"transpose": 0, "volume": 1}
ZONE_PARAMS = {"sample": 38, "volume": 39, "pan": 40, "coarse": 41, "fine": 42, "root": 44, "key_low": 45,
               "key_high": 47, "vel_low": 49, "vel_high": 51}
VOICE_PARAMS = {"non_transpose": 57, "glide_rate": 63, "glide_curve": 64, "solo": 65, "assign_group": 66,
                "submix": 69, "filter_type": 82, "cutoff": 83, "q": 84, "lfo1_rate": 105, "lfo1_shape": 106}
AMP_ENV, FILTER_ENV, AUX_ENV = 70, 93, 117  # an envelope: the first of six (rate, level) pairs, SEGMENTS in order
SEGMENTS = ["atk1", "atk2", "dcy1", "dcy2", "rls1", "rls2"]
CORD0, CORDS = 129, 18                      # patch cords: (source, destination, amount) triples from CORD0
MIDI_MODE = 199                             # 2 = multi
OUTPUT_HEADROOM, OUTPUT_BOOST = 185, 186    # Master > Setup > Output: headroom in dB (3), boost 0/1 (+12 dB; a RAM test resets it to 0)
# multimode: "channel" (1-based) selects the channel the others act on
MULTIMODE_PARAMS = {"channel": 246, "preset": 247, "volume": 248, "pan": 249, "submix": 250}


def env_param(env, segment, level=False):
    """The id of an envelope segment's rate (or level): `env_param(AMP_ENV, "rls1")`."""
    return env + 2 * SEGMENTS.index(segment) + (1 if level else 0)


def is_zone_param(pid):
    """Zone ids act on the selected zone (on the voice, if none is selected); the rest are the voice's."""
    return 37 <= pid <= 56


# ---- values by name
SOURCES = {"off": 0, "key+": 8, "key~": 9, "vel+": 10, "vel~": 11, "vel<": 12, "pitch_wheel": 16, "mod_wheel": 17,
           "pressure": 18, "pedal": 19, "midi_a": 20, "midi_b": 21, "footsw1": 22, "midi_c": 32, "midi_d": 33,
           "midi_e": 34, "midi_f": 35, "midi_g": 36, "midi_h": 37, "key_glide": 48, "amp_env+": 72, "filter_env+": 80,
           "filter_env~": 81, "aux_env+": 88, "lfo1~": 96, "lfo1+": 97}
DESTS = {"off": 0, "key_sustain": 8, "fine_pitch": 47, "pitch": 48, "glide": 49, "cutoff": 56, "resonance": 57,
         "amp_volume": 64, "amp_pan": 65, "amp_env_rates": 72, "amp_env_attack": 73, "amp_env_decay": 74,
         "amp_env_release": 75, "filter_env_rates": 80, "filter_env_attack": 81, "filter_env_decay": 82,
         "filter_env_release": 83, **{f"cord{k}_amount": 168 + k for k in range(CORDS)}}
SOLO = {"off": 0, "multi_trigger": 1, "melody_last": 2, "melody_low": 3, "melody_high": 4, "synth_last": 5,
        "synth_low": 6, "synth_high": 7, "fingered_glide": 8}


# ---- the 4.63 monitor (our patched build of EOS 4.62; written up at https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400)
# `F0 18 21 dd 55 60 op ... F7`. Numbers are 7-bit, multi-byte ones LSB first; addresses are cut to 24 bits. A reply
# carries op | 0x40 (`55 60 40` answers a ping); `55 60 7F op` is an error; the unit ignores ops 40-7F, so a reply
# looped back to its MIDI IN is dropped. Stock 4.62 ignores all of it. Untested on the unit.
C_MONITOR = 0x60
MON_PING, MON_PEEK, MON_POKE, MON_CALL, MON_ERROR = 0x00, 0x01, 0x02, 0x03, 0x7F
MON_REPLY = 0x40                            # added to an op in its reply
MON_MAX_PEEK, MON_MAX_POKE = 120, 249       # bytes per message (EOS drops SysEx over 509 bytes from the 55)
MON_POKE_FLOOR, MON_TOP = 0x200000, 0x1000000      # no poke below (flash, boot ROM); nothing past 0xFFFFFF
MON_GATES = 0xFFC3E0                        # the gate table in RAM (the boot zeroes it)
MON_GATE = {"ext": 0x00, "clock": 0x04, "spp": 0x08, "panel": 0x0C, "wheel": 0x10}     # offsets in it
MON_RESERVED = 0x18                         # gate table +0x18: the reserved RAM block's base, +0x1C its size


def v7(value, n):
    """value as n 7-bit bytes, LSB first."""
    return [(value >> (7 * i)) & 0x7F for i in range(n)]


def from7(b):
    """The value of 7-bit bytes, LSB first."""
    return sum((x & 0x7F) << (7 * i) for i, x in enumerate(b))


def nibbles(data):
    """Each byte as two 7-bit bytes, high nibble first (the monitor's data form)."""
    return [x for b in data for x in (b >> 4, b & 0x0F)]


def from_nibbles(b):
    """Bytes from nibble pairs, as the monitor reads them: (high << 4) & 0xF0 | low & 0x0F."""
    return bytes(((b[i] << 4) & 0xF0) | (b[i + 1] & 0x0F) for i in range(0, len(b) - 1, 2))


def mon_ping(device):
    return editor(device, C_MONITOR, MON_PING)


def mon_peek(device, addr, n):
    return editor(device, C_MONITOR, MON_PEEK, *v7(addr, 5), *v7(n, 2))


def mon_poke(device, addr, data):
    return editor(device, C_MONITOR, MON_POKE, *v7(addr, 5), *v7(len(data), 2), *nibbles(data))


def mon_call(device, addr, args=()):
    """Call addr as `int f(u8 *msg, int len)`; args (7-bit bytes) follow the address in msg."""
    return editor(device, C_MONITOR, MON_CALL, *v7(addr, 5), *args)


def mon_reply(m, device):
    """A monitor reply from this unit as (op, payload): op is the request's op (the reply's less 0x40), or MON_ERROR
    with payload [the refused op]. None if m isn't one."""
    m = list(m)
    if not (is_editor(m, device, C_MONITOR) and len(m) >= 8 and m[-1] == 0xF7 and m[6] >= MON_REPLY):
        return None
    op = m[6]
    return (MON_ERROR if op == MON_ERROR else op - MON_REPLY), m[7:-1]



# ---- 4.63: fast sound-memory read ("sread"), a routine the host uploads into the reserved RAM and sets as the
# `55 61` handler (gate 0); nothing is flashed. Built and emulated by lab/e64patch/stream463.py (its --hex is the
# bytes below); measured on the unit 17 Dec 2026: 2,635 bytes/s, about 6.5x MIDI Sample Dump. the E6400 write-up, "Sample
# memory over the host port".
#   55 61 a0..a4 n0..n2           read n bytes (1-16384) of sound memory from byte address a
#   -> 55 61 40 k0 k1 <packed>    block k: 252 bytes (the last: the rest), 7 bytes packed as 8 (a top-bits byte first)
#   -> 55 61 41 s0..s4            the end: the 32-bit sum of the n bytes;   55 61 7F 00: refused
SREAD = 0x61
SREAD_BASE = 0xF7BA00
SREAD_BLOCK, SREAD_MAX = 252, 16384
SREAD_DATA, SREAD_END, SREAD_REFUSED = 0x40, 0x41, 0x7F
SAMPLE_PTRS = 0xF4C5B8              # 1,000 longs: sample n's RAM header (0 = no sample n); the header is E3S1's 0x5C
SAMPLE_HDR = {"start": 0x14, "end": 0x1C, "loop_start": 0x24, "loop_end": 0x2C, "rate": 0x34, "flags": 0x3A,
              "base": 0x3C}          # longs, [left, right] at +0 / +4 (rate: one long, Hz); data = base + start..end
SREAD_CODE = bytes.fromhex(
    "4e56fda848e73f38246e00080cae0000000b000c6600012c0c2a006100016600014c43ea0007720561000186280043ea000a7203"
    "6100017a2a00670001060c8500004000620000fc7c007e0024050c82000000fc6306243c000000fc41eefda8703f429851c8fffc"
    "2f02200408c0001e2f00486efda84eb90010e17c4fef000c41eefda82002538072001218de8151c8fff847eefeb016fc001816fc"
    "002116f900f065bd16fc005516fc006116fc004020060200007f16c02006ee880200007f16c041eefda826025c8386fc00075343"
    "224b528b720070001698089b0007670201c152000c00000766ee128151cbffe216fc00f7610000804a806b000072d8829a825286"
    "4a856600ff4447eefeb016fc001816fc002116f900f065bd16fc005516fc006116fc0041720420070200007f16c0ee8f51c9fff4"
    "16fc00f761000038602c47eefeb016fc001816fc002116f900f065bd16fc005516fc006116fc007f421b16fc00f76100000e6002"
    "70004cdf1cfc4e5e4e75200b41eefeb09088223c00800000207900f065ce2610d6800c8300000ed86308538166ea70ff4e752f00"
    "486efeb04eb90011249e508f70004e757000ef888021534166f84e75"
)


def sread(device, addr, n):
    return editor(device, SREAD, *v7(addr, 5), *v7(n, 3))


def pack7(data):
    """7 bytes as 8: a byte of their top bits (bit j for byte j), then their low 7 bits; the last group zero-padded."""
    out = []
    for g in range(0, len(data), 7):
        grp = bytes(data[g:g + 7]).ljust(7, b"\0")
        out += [sum(1 << j for j, b in enumerate(grp) if b & 0x80)] + [b & 0x7F for b in grp]
    return out


def unpack7(b):
    out = bytearray()
    for g in range(0, len(b) - len(b) % 8, 8):
        out += bytes(x | (0x80 if b[g] >> j & 1 else 0) for j, x in enumerate(b[g + 1:g + 8]))
    return bytes(out)


def sread_reply(m, device):
    """An sread reply from this unit as (kind, value): (SREAD_DATA, (k, 252 or fewer padded bytes)),
    (SREAD_END, sum) or (SREAD_REFUSED, None); None if m isn't one."""
    m = list(m)
    if not (is_editor(m, device, SREAD) and len(m) >= 8 and m[-1] == 0xF7):
        return None
    kind = m[6]
    if kind == SREAD_DATA and len(m) >= 10:
        return kind, (from7(m[7:9]), unpack7(m[9:-1]))
    if kind == SREAD_END and len(m) == 13:
        return kind, from7(m[7:12])
    if kind == SREAD_REFUSED:
        return kind, None
    return None

# ---- the rack's front-panel keys by name (remote panel `40` key codes; the E6400 write-up, "The rack's button codes",
# from the key table and Panel Test's names). Keys 81-87, 97 and 103 are unused; 0x15-0x50 are keyboard notes.
KEYS = {"preset_manage": 88, "sample_manage": 89, "preset_edit": 90, "sample_edit": 91, "master": 92, "disk": 93,
        "exit": 94, "assign1": 95, "assign2": 96, "assign3": 99, "audition": 101,
        "f1": 98, "f2": 100, "f3": 102, "f4": 104, "f5": 106, "f6": 108, "prev_page": 105, "next_page": 107,
        "enter": 109, "up": 110, "left": 111, "right": 112, "down": 113, "dec": 114, "inc": 115,
        **{str(d): 115 + d for d in range(1, 10)}, "0": 126, "minus": 125, "dot": 127}


# ---- universal Device Inquiry (to tell a stock/patched E6400 apart from silence)
IDENTITY_REQUEST = [0xF0, 0x7E, 0x7F, 0x06, 0x01, 0xF7]
E6400_MODEL = (0x01, 0x04, 0x06, 0x05)          # family and member in an E6400's Device Inquiry reply


def identity_reply(m):
    """(software version, (family, family, member, member)) if m is a Device Inquiry reply from E-mu, else None."""
    m = list(m)
    if len(m) >= 15 and m[:2] == [0xF0, 0x7E] and m[3:5] == [0x06, 0x02] and m[5] == EMU:
        return bytes(m[10:14]).decode("ascii", "replace"), tuple(m[6:10])
    return None


def is_panel(m, cmd=None) -> bool:
    """Is m a remote-panel message (product 0x7F), and, with cmd, that command?"""
    return len(m) > 6 and list(m[:3]) == [0xF0, EMU, PANEL] and (cmd is None or m[5] == cmd)


KEY_NAMES = {v: k for k, v in KEYS.items()}


def key_code(name) -> int:
    """A key by name (KEYS) or by number."""
    if isinstance(name, int):
        return name
    if name.lower() in KEYS:
        return KEYS[name.lower()]
    try:
        return int(name, 0)
    except ValueError:
        raise KeyError(f"no key {name!r} (names: {', '.join(KEYS)})") from None


def key_names() -> list:
    return sorted(KEYS)


class E6400Error(RuntimeError):
    """Something the E6400 driver couldn't do (no reply, a screen dump that doesn't parse, a refused poke)."""


# ---- the screen (240x64): a `51` panel request is answered with a `50` reply whose body decode_screen reads
QUADS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"


def decode_screen(s) -> list:
    """A screen reply's body (`01 01`, x, y, w, h as 14-bit pairs, then 7 pixels a byte, MSB first, row by row)
    -> rows of pixels, 1 = dark."""
    s = bytes(s)
    if len(s) < 10 or s[:2] != b"\x01\x01":
        raise E6400Error("not a screen dump")
    _x, _y, w, h = (s[2 + 2 * k] | s[3 + 2 * k] << 7 for k in range(4))
    bits = [(b >> (6 - k)) & 1 for b in s[10:] for k in range(7)]
    if not w or not h or len(bits) < w * h:
        raise E6400Error(f"screen dump too short: {len(bits)} bits for {w}x{h}")
    return [bits[r * w:(r + 1) * w] for r in range(h)]


def encode_screen(rows) -> list:
    """decode_screen()'s inverse (the sim uses it)."""
    h, w = len(rows), len(rows[0])
    bits = [b for r in rows for b in r]
    bits += [0] * (-len(bits) % 7)
    data = [int("".join(map(str, bits[i:i + 7])), 2) for i in range(0, len(bits), 7)]
    out = [1, 1]
    for v in (0, 0, w, h):
        out += u14(v)
    return out + data


def render_screen(rows) -> str:
    """Pixel art for a terminal: 2x2 pixels a character (120x32 for the whole screen)."""
    h, w = len(rows), len(rows[0])

    def px(x, y):
        return rows[y][x] if x < w and y < h else 0
    lines = []
    for y in range(0, h, 2):
        cells = [px(x, y) | px(x + 1, y) << 1 | px(x, y + 1) << 2 | px(x + 1, y + 1) << 3 for x in range(0, w, 2)]
        lines.append("".join(QUADS[c] for c in cells).rstrip())
    top, bot, side = "┌" + "─" * (w // 2) + "┐", "└" + "─" * (w // 2) + "┘", "│"
    return "\n".join([top] + [side + ln for ln in lines] + [bot])


def screen_png(rows, scale: int = 3) -> bytes:
    """Pixel rows -> a greyscale PNG (no dependencies): dark pixels in the LCD's blue, the rest pale."""
    import struct
    import zlib
    w, h = len(rows[0]) * scale, len(rows) * scale
    ink, paper = (0x3C, 0x46, 0xB4), (0xF4, 0xF6, 0xE4)
    raw = bytearray()
    for r in rows:
        line = b"\x00" + b"".join(bytes(ink if px else paper) * scale for px in r)
        raw += line * scale

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


def screen_diff(a: bytes, b: bytes) -> float:
    """The share of bytes that differ between two raw screen bodies (1.0 if either is empty)."""
    if not a or not b:
        return 1.0
    n = max(len(a), len(b))
    return (sum(x != y for x, y in zip(a, b)) + abs(len(a) - len(b))) / n
