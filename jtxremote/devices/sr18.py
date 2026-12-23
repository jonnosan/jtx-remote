"""Alesis SR-18 (and the Akai XR20, same LD32 board/image) plugin, over our unofficial V2.07 firmware.

V2.07 is an unofficial build of stock V1.02 (NOT an Alesis release) that adds a SysEx **monitor** — the stock
firmware has no read command of any kind. Its on-screen version string reads "V2.07" to mark it. This plugin is
the host side of it. Flashing it can brick the unit; see the write-up below.

Capability now: **Monitor** — ping / peek / poke / call, over `F0 00 00 0E 2D 08 <op> … F7` (the XR20 header
`F0 47 6E 08 …` reaches the same code; replies use the SR-18 header). A stock unit ignores command `0x08`, so
`ping()` says whether V2.07 is running, and `identify()` which product it runs as (the app's product byte, below).
Built on that, `read_flash`/`read_bank`/`select_bank` download the banked parallel NOR (boot loader, app, and the
**sound ROM** / sample banks) by wrapping peek + the `0x20100000` bank latch — reading is non-destructive and the
latch is restored to bank 0. A `FakeSR18` Port is included for tests.

Staged for later increments (built and proven off line, not yet run on a unit): RemotePanel (key injection by
posting the key message; screen read by peeking the LCD buffer), the remote channel-set helper (poke the Setup
struct + save), the backup trigger, and Firmware.build_image_file (fold the monitor blob + the two edits in, as the
e6400 plugin does for EOS 4.63). `FLASH_HELP` below is the public recovery path.

Numbers on the wire are 7-bit **LSB-first** (addresses 5 bytes, lengths 2); data bytes are nibble pairs, high
nibble first. This file depends only on that wire format. The monitor, the splice, the reflash-over-MIDI path and
a patcher that builds V2.07 from your own stock image are written up at
https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/sr18/firmware-v2.07.md.
"""

from __future__ import annotations

from ..core.capabilities import Monitor
from ..core.registry import register

HDR = (0x00, 0x00, 0x0E, 0x2D)          # Alesis, product 0x2D (SR-18); replies use this
XR20_HDR = (0x47, 0x6E)                 # Akai, product 0x6E (XR20): the parser takes it too
MON_CMD = 0x08                          # the monitor command byte V2.07 adds to the dispatcher
PING, PEEK, POKE, CALL = 0x00, 0x01, 0x02, 0x03
REPLY, ERROR = 0x40, 0x7F               # reply op = request op | 0x40; 0x7F is an error
MON_MAX_PEEK = 48                       # bytes per message; conservative vs the stock buffer, confirm on the unit
MON_MAX_POKE = 48
PING_TIMEOUT = 0.5                      # a stock unit never answers 0x08

# The Setup struct in RAM (.bss). From the serialiser SetupToStored: base + 0x14 + layer*16 is that layer's
# 4-byte header [channel, IN, OUT, NOTEMAP] then 12 pad notes. Reception reads these, so a poke to the channel
# byte takes effect live. (Read from the firmware; no service manual.)
SETUP_BASE = 0x0042EE90
LAYERS = {"drums": 0, "perc": 1, "bass": 2}
_LAYER_STRIDE = 16
_CHANNEL_OFF = 0x14

# Persisting the Setup across a power-cycle: FUN_0000f67a (runtime 0xf67a) is the app's own *no-argument*
# save-and-notify handler -- it broadcasts 0x8000007, then runs SetupToStored (RAM Setup -> 128-byte buffer) and
# writes that buffer to the setup file on the serial flash, all through the firmware's tested path. So the monitor
# triggers a persist with a plain `call` (no args needed). This writes persistent memory; the setup is expendable
# (a factory reset restores it), but it is still a flash write, so persist=True is opt-in. (Read from the firmware.)
SAVE_SETUP = 0x0000F67A

# The app/boot/sound-ROM parallel NOR is memory-mapped into the Blackfin async bank at 0x20000000 in a 1 MB
# window, and banked: a hardware latch at 0x20100000 selects which 1 MB bank is visible there. The firmware's
# flash-address helper writes (bank << 8) to the latch; a plain byte write of [0x00, bank] does the same (the low
# byte is always 0). 32 banks x 1 MB = the 32 MB device. Bank 0 holds the boot loader + app; the sound ROM (the
# sample banks) is in the upper banks. Reading the NOR is non-destructive -- only the latch is written, and it is
# restored to bank 0 afterwards. (Read from the firmware + verified on the unit.)
FLASH_WINDOW = 0x20000000        # the 1 MB mapped NOR window
FLASH_BANK_LATCH = 0x20100000    # write (bank << 8) here to select the visible 1 MB bank
FLASH_BANK_BYTES = 0x100000      # 1 MB per bank
FLASH_NUM_BANKS = 0x20           # 32 banks (the firmware asserts FLASH_BYTES = 0x2000000)

# The Blackfin CORE MMRs (0xFFE00000+) -- event vectors (EVT), CEC, core timer, cache/MMU. A plain byte peek/poke
# of this region faults the core and HALTS the firmware (scrolling an assert), so the unit needs a power cycle:
# learned the hard way reading EVT1 (0xffe02004) on 18 Dec 2026. The host refuses the whole region.
CORE_MMR_LO = 0xFFE00000


def _refuse_core_mmr(addr: int, length: int, what: str) -> None:
    if addr + max(length, 1) > CORE_MMR_LO:          # range reaches into 0xFFE00000+
        raise SR18Error(f"{what} {addr:#010x} (+{length}) hits the Blackfin core MMRs (>= {CORE_MMR_LO:#x}): "
                        f"a core-MMR access faults and wedges the unit (power-cycle). Refused.")


# Which product the app runs as. At start-up the 1.02 app (and so V2.07) writes ONE byte here (code at 0x023BC:
# B[0x42EBE4] = (probe == 0)) and forks on it in about sixteen places: zero gives "Alesis"/"SR18", non-zero
# "Akai"/"XR20". The XR20 is the same LD32 board and very likely runs the same image (unconfirmed: the Akai update
# file has not been compared). Read from the firmware; untested on a unit. Reading it is a plain one-byte peek.
PRODUCT_BYTE = 0x0042EBE4
PRODUCTS = {"sr18": "Alesis SR-18", "xr20": "Akai XR20"}
HEADER_NAMES = {"sr18": "SR-18", "xr20": "XR20"}
XR20_UNTESTED = ("Akai XR20: untested on a unit. Writes are allowed, but nothing has been tried on an XR20; its "
                 "factory sounds differ from an SR-18's.")


def product_of(byte: int):
    """(key, name) for the product byte: 0 -> sr18, 1 -> xr20 (what the app stores), else (None, "unknown (byte N)")."""
    if byte == 0:
        return "sr18", PRODUCTS["sr18"]
    if byte == 1:
        return "xr20", PRODUCTS["xr20"]
    return None, f"unknown (byte {byte})"


def channel_addr(layer: str) -> int:
    if layer not in LAYERS:
        raise KeyError(f"layer is one of {sorted(LAYERS)}")
    return SETUP_BASE + _CHANNEL_OFF + LAYERS[layer] * _LAYER_STRIDE

FLASH_HELP = (
    "Flash V2.07 the same way as a stock SR-18 OS update, on the boot loader's path (V2.07 does not touch the\n"
    "boot loader, so this still works even if V2.07 boots wrong):\n"
    "  1. Power on holding REC. The screen shows 'Download Ready' (if it stays blank the hardware needs repair).\n"
    "  2. Send the .syx from a computer (SysEx Librarian on a Mac, MIDI-OX on Windows) over a clean USB-MIDI link\n"
    "     — not a noisy DIN run; the brick reports are corruption mid-transfer, not bad files.\n"
    "  3. To revert, resend stock ld32-app-1.02.syx the same way. If the app won't boot at all, factory-reset with\n"
    "     SAVE/COPY + ERASE held at power-on (this wipes patterns/songs/setup, which live on a separate chip).\n"
    "Use a shelved/spare unit, never one in service: the stock update is documented-unreliable."
)


# ---- wire codec --------------------------------------------------------------------------------------------
def v7(value: int, n: int) -> list[int]:
    """`value` as `n` 7-bit bytes, least significant first."""
    return [(value >> (7 * i)) & 0x7F for i in range(n)]


def from_v7(bs) -> int:
    v = 0
    for i, b in enumerate(bs):
        v |= (b & 0x7F) << (7 * i)
    return v


def nibbles(data: bytes) -> list[int]:
    """Each byte as two 7-bit bytes, high nibble first."""
    return [x for b in data for x in ((b >> 4) & 0x0F, b & 0x0F)]


def from_nibbles(payload) -> bytes:
    """Nibble pairs (high first) back to bytes."""
    n = len(payload) - (len(payload) % 2)
    return bytes(((payload[i] & 0x0F) << 4) | (payload[i + 1] & 0x0F) for i in range(0, n, 2))


def frame(op: int, payload=(), product: str = "sr18") -> list[int]:
    """One monitor message. `product="xr20"` uses the XR20 header `F0 47 6E 08` (the simulator's XR20 replies)."""
    if product == "xr20":
        return [0xF0, *XR20_HDR, MON_CMD, op, *payload, 0xF7]
    return [0xF0, *HDR, MON_CMD, op, *payload, 0xF7]


def header_of(msg):
    """Which header a monitor message carries: "sr18", "xr20", or None (not one of ours)."""
    m = list(msg)
    if parse(m) is None:
        return None
    return "sr18" if m[1:5] == list(HDR) else "xr20"


def parse(msg):
    """`(op, payload)` for one of our replies/requests, or None. Accepts both the SR-18 and XR20 headers."""
    m = list(msg)
    if len(m) < 6 or m[0] != 0xF0 or m[-1] != 0xF7:
        return None
    if len(m) >= 8 and m[1:6] == [0x00, 0x00, 0x0E, 0x2D, MON_CMD]:     # SR-18: F0 00 00 0E 2D 08 <op> …
        return m[6], m[7:-1]
    if m[1:4] == [0x47, 0x6E, MON_CMD]:                      # XR20: F0 47 6E 08 <op> … (6 bytes at the least)
        return m[4], m[5:-1]
    return None


class SR18Error(RuntimeError):
    pass


class MonitorRefused(SR18Error):
    """The monitor answered with an ERROR reply (`0x7F`): the unit is on V2.07 and heard us, but refused the
    request. `op` is the request op it names (None if the reply carried none)."""

    def __init__(self, msg: str, op=None):
        super().__init__(msg)
        self.op = op


@register("sr18")
class SR18(Monitor):
    """Alesis SR-18 / Akai XR20 on V2.07, over a Port (`send`/`recv`). Pass `port=None` for codec-only use."""

    def __init__(self, port=None, reply_timeout: float = 1.0):
        self.port = port
        self.reply_timeout = reply_timeout
        self.last_header = None          # "sr18" / "xr20": the header of the last reply taken
        # A reply that missed its timeout may still arrive, and a call reply carries no address: after any timeout
        # the next request first sends a ping and reads until that ping's reply, so nothing late is taken for it.
        self.stale = False
        self.strays = 0                  # replies skipped: late ones read past, and peek/poke replies for another address

    # -- transport
    def _send(self, op, payload=()):
        self.port.send(bytes(frame(op, payload)))

    def _drain(self):
        while self.port.recv(0) is not None:
            pass

    def _await(self, want_op, timeout=None, match=None, errors=True):
        """The payload of the first `want_op` reply (that `match`es, if given: another is a stray, skipped and
        counted) within the timeout, else None, and the driver is stale until a ping is answered. An ERROR reply
        raises MonitorRefused; with `errors=False` only one that names the request's own op does (others are
        strays: a late reply to an earlier request)."""
        import time
        end = time.monotonic() + (self.reply_timeout if timeout is None else timeout)
        while (left := end - time.monotonic()) > 0:
            m = self.port.recv(left)
            if m is None:
                continue
            p = parse(m)
            if p is None:
                continue
            if p[0] == ERROR:
                refused = p[1][0] if p[1] else None
                if not errors and refused != want_op - REPLY:
                    self.strays += 1
                    continue
                raise MonitorRefused(f"monitor error for op {want_op - REPLY:#x} (refused op "
                                     f"{'?' if refused is None else refused})", refused)
            if p[0] == want_op:
                if match is not None and not match(p[1]):
                    self.strays += 1
                    continue
                self.last_header = header_of(m)
                return p[1]
            if p[0] & REPLY:                       # a reply to something else (an echoed request isn't counted)
                self.strays += 1
        self.stale = True
        return None

    def _resync(self):
        """After a timeout: one ping, and everything before its reply read past (never a request repeated)."""
        if not self.stale:
            return
        self._drain()
        self._send(PING)
        try:
            p = self._await(PING | REPLY, errors=False)
        except MonitorRefused:                     # it named our ping: in step again
            p = ()
        if p is None:
            raise SR18Error("the unit did not answer the ping sent after a timeout (power-cycle it?); "
                            "nothing more was sent")
        self.stale = False

    # -- Monitor
    def ping(self) -> bool:
        """Is the V2.07 monitor answering? (A stock unit ignores 0x08.)"""
        return self.version() is not None

    def ping_state(self, timeout: float = PING_TIMEOUT):
        """One ping, told three ways: `("ok", (version, signature))` when the monitor answers; `("error", op)` when
        an ERROR reply comes back (something on this port speaks the monitor and refused; `op` as it named it, or
        None, also for a reply too short to read); `("silent", None)` when nothing answers in `timeout` (a stock
        unit, the wrong port, a cable)."""
        self._drain()
        self._send(PING)
        try:                                       # after a timeout an ERROR for another op is a late one: skipped
            p = self._await(PING | REPLY, timeout, errors=not self.stale)
        except MonitorRefused as e:
            self.stale = False
            return ("error", e.op)
        if p is None:
            return ("silent", None)
        self.stale = False
        return ("ok", (p[0], p[1])) if len(p) >= 2 else ("error", None)

    def version(self, timeout: float = PING_TIMEOUT):
        """(monitor version, signature byte) from the ping reply, or None if it did not answer (an ERROR reply
        and silence both give None here; `ping_state` tells them apart)."""
        state, value = self.ping_state(timeout)
        return value if state == "ok" else None

    def identify(self) -> dict:
        """Which product the unit runs as: one read-only peek of `PRODUCT_BYTE`. Returns `{"byte", "key", "product",
        "header", "warning"}`: `key` "sr18" / "xr20" / None, `product` "Alesis SR-18" / "Akai XR20" /
        "unknown (byte N)", `header` the header the peek reply came with ("sr18" / "xr20"), and `warning` a sentence
        when the byte and the header disagree in a way V2.07 does not explain (else None). A disagreement is reported, never refused. An XR20 is
        allowed everything an SR-18 is, untested (`XR20_UNTESTED`). Raises SR18Error if the peek is not answered."""
        b = self.peek(PRODUCT_BYTE, 1)[0]
        key, name = product_of(b)
        header = self.last_header
        warning = None
        # V2.07's monitor as built replies with the SR-18 header on both products, so an XR20 answering with it is
        # expected and not worth a warning; only the reverse (an SR-18 byte with the XR20 header) is.
        if key is not None and header is not None and header != key and not (key == "xr20" and header == "sr18"):
            warning = f"the product byte says {name} but the reply came with the {HEADER_NAMES[header]} header"
        return {"byte": b, "key": key, "product": name, "header": header, "warning": warning}

    def peek(self, addr: int, length: int) -> bytes:
        _refuse_core_mmr(addr, length, "peek")
        out = bytearray()
        while len(out) < length:
            n = min(MON_MAX_PEEK, length - len(out))
            a = addr + len(out)
            self._resync()
            self._drain()
            self._send(PEEK, [*v7(a, 5), *v7(n, 2)])
            # a reply for another address or length is a stray (a late one, or a duplicate): skipped, counted
            p = self._await(PEEK | REPLY, match=lambda q: from_v7(q[0:5]) == a and from_v7(q[5:7]) == n)
            if p is None:
                raise SR18Error(f"no peek reply for {a:#010x} (+{n})")
            got = from_nibbles(p[7:])[:n]
            if not got:                                  # else it would ask for the same bytes forever
                raise SR18Error(f"peek {a:#010x}: the reply carries no data")
            out += got
        return bytes(out)

    def poke(self, addr: int, data: bytes) -> None:
        data = bytes(data)
        _refuse_core_mmr(addr, len(data), "poke")
        done = 0
        while done < len(data):
            chunk = data[done:done + MON_MAX_POKE]
            a = addr + done
            self._resync()
            self._drain()
            self._send(POKE, [*v7(a, 5), *v7(len(chunk), 2), *nibbles(chunk)])
            p = self._await(POKE | REPLY, match=lambda q: from_v7(q[0:5]) == a)      # another address: a stray
            if p is None:
                raise SR18Error(f"no poke reply for {a:#010x} (+{len(chunk)})")
            want = sum(chunk) & 0x7F
            if p[5] != want:
                raise SR18Error(f"poke {a:#010x}: unit's sum {p[5]:#x} != {want:#x} (bytes not stored)")
            done += len(chunk)

    def call(self, target: int, arg0: int = 0, arg1: int = 0) -> int:
        """Run the routine at `target`; returns its d0. (V2.07 calls it with r0=r1=0; args reserved.) Its reply
        carries no address, so after any timeout `_resync` runs first; a call is never sent again by itself."""
        self._resync()
        self._drain()
        self._send(CALL, v7(target, 5))
        p = self._await(CALL | REPLY)
        if p is None:
            raise SR18Error(f"no call reply from {target:#010x}")
        return from_v7(p[0:5])

    # -- reading the banked parallel NOR (boot loader, app, and the sound ROM / sample banks)
    def select_bank(self, bank: int) -> None:
        """Make NOR `bank` (0..31) visible in the 0x20000000 window by writing (bank<<8) to the latch. Reversible;
        `read_flash`/`read_bank` restore bank 0 when done. Writing the latch is a poke but does not alter the NOR."""
        if not 0 <= bank < FLASH_NUM_BANKS:
            raise SR18Error(f"bank is 0..{FLASH_NUM_BANKS - 1}")
        self.poke(FLASH_BANK_LATCH, bytes([bank << 8 & 0xFF, bank << 8 >> 8 & 0xFF]))   # (bank<<8) little-endian

    def read_flash(self, flash_off: int, length: int, restore: bool = True, progress=None) -> bytes:
        """Read `length` bytes from absolute NOR offset `flash_off` (0 .. 32 MB), switching banks as needed.
        The NOR is memory-mapped, so each bank is read with plain `peek` of the 0x20000000 window; this wraps the
        bank latch so a read can cross 1 MB bank boundaries. Non-destructive (only the latch is written); bank 0 is
        restored at the end unless `restore=False`. `progress(done, length)` is called as it goes, if given."""
        if flash_off < 0 or length < 0 or flash_off + length > FLASH_NUM_BANKS * FLASH_BANK_BYTES:
            raise SR18Error(f"flash range {flash_off:#x}+{length} is outside 0..{FLASH_NUM_BANKS * FLASH_BANK_BYTES:#x}")
        out = bytearray()
        cur = None
        try:
            while len(out) < length:
                off = flash_off + len(out)
                bank, within = divmod(off, FLASH_BANK_BYTES)
                if bank != cur:
                    self.select_bank(bank)
                    cur = bank
                take = min(length - len(out), FLASH_BANK_BYTES - within)
                out += self.peek(FLASH_WINDOW + within, take)
                if progress:
                    progress(len(out), length)
        finally:
            if restore and cur not in (None, 0):
                self.select_bank(0)
        return bytes(out)

    def read_bank(self, bank: int, progress=None) -> bytes:
        """Download one entire 1 MB NOR bank. `read_bank(0)` is boot loader + app; the sound ROM is in the upper
        banks (the sound-ROM directory is at flash 0x80000, i.e. bank 0 offset 0x80000)."""
        return self.read_flash(bank * FLASH_BANK_BYTES, FLASH_BANK_BYTES, progress=progress)

    def sound_rom(self):
        """A read-only `SoundRom` view of the factory sound ROM, backed by this unit's live `read_flash`
        (`sr18_soundrom`). Decodes the sample / sound / kit hierarchy; never writes the device."""
        from .sr18_soundrom import SoundRom
        return SoundRom(self.read_flash)

    @classmethod
    def cli_verbs(cls):
        """The SR-18-specific `jtx-remote` verbs (catalogue / get-sample / get-sound); see `sr18_cli`."""
        from .sr18_cli import verbs
        return verbs()

    # -- the per-layer MIDI channel (the one guest setting with no stock remote path at all)
    def channel(self, layer: str) -> int:
        """The receive channel of `layer` (drums/perc/bass): 0 = OMNI, 1-16."""
        return self.peek(channel_addr(layer), 1)[0]

    def channels(self) -> dict:
        return {name: self.channel(name) for name in LAYERS}

    def set_channel(self, layer: str, ch: int, persist: bool = False) -> None:
        """Set `layer`'s receive channel (0 = OMNI, 1-16) **live** — it takes effect at once, because reception
        reads the Setup struct in RAM. With `persist=True` it also writes the setup to the serial flash
        (`save_setup`) so it survives a power-cycle. Without it the change reverts on power-cycle. There is no
        stock remote path for this at all — the channel is panel-only on an unpatched unit."""
        if not 0 <= ch <= 16:
            raise SR18Error("channel is 0 (OMNI) .. 16")
        self.poke(channel_addr(layer), bytes([ch]))
        if persist:
            self.save_setup()

    def save_setup(self) -> None:
        """Persist the current RAM Setup to the serial flash, via the firmware's own save-and-notify handler
        (`SAVE_SETUP` = runtime 0xf67a): it runs SetupToStored + writes the 128-byte setup file. Use after
        poking Setup fields so they survive a power-cycle. This writes persistent memory (the setup is expendable;
        a factory reset restores it)."""
        self.call(SAVE_SETUP)

    def flash_help(self) -> str:
        return FLASH_HELP

    # -- panel keys pressed as a finger presses them (peek + poke of the idle key bytes; no writer, no call)
    def virtual_keys(self, clock=None, verify: bool = True):
        """A `sr18_keys.VirtualKeys` on this unit: `press`, `chord("MUTE", "DRUM")`, `key_down` / `key_up`,
        `holding(...)`. Use it as a context manager so no key is left held."""
        from .sr18_keys import VirtualKeys
        return VirtualKeys(self, clock=clock, verify=verify)


# ---- a simulated SR-18 on V2.07 (a Port) for tests -------------------------------------------------------
class FakeSR18:
    """A fake Port modelling an SR-18/XR20 on V2.07: answers ping/peek/poke/call over a RAM map. `product="xr20"`
    sets the product byte and answers with the XR20 header (V2.07 itself replies with the SR-18 header). `os="1.02"`
    models a stock unit that ignores the monitor command. `calls[target] = value` sets what a call returns; a
    poke into a refused region (sample flash / serial flash / peripheral MMRs) is dropped unless `unsafe=True`."""

    MON_VER, MON_SIG = 0x01, 0x4D

    def __init__(self, os: str = "V2.07", unsafe: bool = False, nor=None, product: str = "sr18"):
        if product not in PRODUCTS:
            raise ValueError(f"product is one of {sorted(PRODUCTS)}")
        self.os = os
        self.product = product
        self.unsafe = unsafe
        self.nor = None if nor is None else bytes(nor)   # a flat NOR image (abs flash offset), else synthetic
        self.mem: dict[int, int] = {}
        self.calls: dict[int, int] = {}
        self._out: list[bytes] = []
        self._factory = {name: ch for name, ch in (("drums", 10), ("perc", 10), ("bass", 1))}
        self._stored: dict[str, int] = {}          # the "serial flash" copy written by save_setup
        self._bank = 0                             # the currently latched NOR bank (set via 0x20100000)
        for name, ch in self._factory.items():     # factory channels in RAM at boot
            self.mem[channel_addr(name)] = ch
        self.mem[PRODUCT_BYTE] = 1 if product == "xr20" else 0

    @staticmethod
    def _norbyte(bank: int, off: int) -> int:
        """Deterministic fake NOR content: distinct per bank so tests can see bank switching work."""
        return (bank * 0x11 + (off & 0xFF)) & 0xFF

    def _nor_read(self, bank: int, within: int, n: int) -> bytes:
        """n bytes from the NOR: a supplied flat image (abs flash offset, 0xFF past its end), else synthetic."""
        if self.nor is None:
            return bytes(self._norbyte(bank, within + i) for i in range(n))
        off = bank * FLASH_BANK_BYTES + within
        chunk = self.nor[off:off + n]
        return chunk + b"\xff" * (n - len(chunk))

    def reboot(self):
        """Model a power-cycle: RAM Setup reloads from the serial-flash copy (save_setup), else factory."""
        for name in LAYERS:
            self.mem[channel_addr(name)] = self._stored.get(name, self._factory[name])
        self._out.clear()

    # default-refused poke regions (mirrors the monitor's safety policy; written up at https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/sr18)
    @staticmethod
    def _refused(addr: int) -> bool:
        return (0xFFC00000 <= addr <= 0xFFFFFFFF            # peripheral MMRs (SPI, UART, …)
                or 0x20000000 <= addr <= 0x2FFFFFFF)        # the parallel/serial flash windows

    def _reply(self, op, payload=()):
        self._out.append(bytes(frame(op, payload, self.product)))

    def send(self, msg):
        p = parse(msg)
        if p is None:
            return
        op, pl = p
        if self.os != "V2.07":                 # stock: the parser rejects 0x08, nothing is sent back
            return
        if op == PING:
            self._reply(PING | REPLY, [self.MON_VER, self.MON_SIG])
        elif op == PEEK and len(pl) >= 7:
            a, n = from_v7(pl[0:5]), from_v7(pl[5:7])
            if FLASH_WINDOW <= a < FLASH_WINDOW + FLASH_BANK_BYTES:      # read the latched NOR bank
                data = self._nor_read(self._bank, a - FLASH_WINDOW, n)
            else:
                data = bytes(self.mem.get(a + i, 0) for i in range(n))
            self._reply(PEEK | REPLY, [*pl[0:7], *nibbles(data)])
        elif op == POKE and len(pl) >= 7:
            a, n = from_v7(pl[0:5]), from_v7(pl[5:7])
            data = from_nibbles(pl[7:7 + 2 * n])
            if a == FLASH_BANK_LATCH:                                   # select the visible NOR bank (bank<<8)
                self._bank = int.from_bytes(data[:2], "little") >> 8
            elif self.unsafe or not any(self._refused(a + i) for i in range(len(data))):
                for i, b in enumerate(data):
                    self.mem[a + i] = b
            self._reply(POKE | REPLY, [*pl[0:5], sum(data) & 0x7F])
        elif op == CALL and len(pl) >= 5:
            a = from_v7(pl[0:5])
            if a == SAVE_SETUP:                     # the firmware save-and-notify handler: persist the Setup
                self._stored = {name: self.mem.get(channel_addr(name), 0) for name in LAYERS}
                self._reply(CALL | REPLY, v7(0, 5))
            else:
                self._reply(CALL | REPLY, v7(self.calls.get(a, 0) & 0xFFFFFFFF, 5))
        else:
            self._reply(ERROR, [op])

    def recv(self, timeout=0):
        return self._out.pop(0) if self._out else None
