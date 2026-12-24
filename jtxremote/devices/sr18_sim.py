"""A simulated SR-18 on the wire: a Port (`send` / `recv(timeout)`) that answers the V2.07 monitor as the unit does,
runs our RAM stub (`sr18_writer.FLASHWRITE`) when it is called, and holds a 32 MB NOR and a 1 MB serial flash, so
the real `SR18` driver and the real `sr18_writer` functions run against it end to end. Powered on holding REC it
is the boot loader instead, and takes firmware-update and recovery downloads (`sr18_download`'s format).

It merges `sr18.FakeSR18`'s framing with the stub semantics of the writer tests' fake, and keeps the rules learned
on the unit. Breaking one either raises `SimRuleBroken` (`strict=True`, for tests) or wedges the sim as the unit
wedges (`strict=False`: no more replies until `power_cycle()`):

- at most `run` (6) data pokes between two calls. This is the writer's policy, not a limit of the unit (the wedge
  it was meant to avoid turned out to be an address, below), so breaking it does not wedge the sim: the poke is
  recorded in `violations`, then stored and answered as the unit does. The stub's own load (14 pokes back to
  back), the bank latch (`dump_rom` sets it before every 16 KB piece, with no call between, for 6 hours on the
  unit) and the idle key bytes (`sr18_keys`: pressing keys needs no call at all) do not count;
- a peek or poke of the Blackfin core MMRs (>= 0xFFE00000) halts the unit;
- a poke into 0x200210-0x20023F (live app code; measured) wedges it;
- a poke into the app's loaded data block 0x425270-0x42E6E2 (`sr18_writer.APP_DATA`: assert text, but also the
  page code's `switch` jump tables), or into its mirror 2 MB up (`APP_DATA_MIRROR`), is refused as a host error: the unit stores it and answers, and freezes later,
  when a page whose table was overwritten is opened (read from the code: the 19 Dec RECORD SETUP hang, with the v1
  stub then at 0x425D00). Neither the host nor the V2.07 monitor itself writes there (the monitor's only stores are
  the poke's own bytes, its stack and the UART), so nothing is exempt. Not strict: recorded and stored;
- key code 9 (RECORD SETUP) posted through the stub freezes it;
- the stub called before it is loaded crashes it;
- an erase or program below the sound ROM (0x80000: boot loader, app, directory start) through the v1 stub is
  refused here as a host error, though the v1 stub on the unit would do it (see `rmw_sector`).

The panel is modelled only as far as the tests need: the PLAY (PAUSE) key toggles the running flag (play, pause),
the STOP key and the transport routines START, CONTINUE and STOP set it, and the screen buffer then reads
PLAYING_TEXT while running and `screen` while stopped. SONG selects song mode. Every key event is recorded in
`key_events` ([(code, "down" | "up")]); op-8 broadcasts are also in `fn_calls`.

The key matrix is modelled as the 1.02 app reads it (`sr18_keys`): raw rows (FF when nothing is pressed; `finger()`
presses a key for real), idle bytes (written at power-on only), pressed = raw XOR idle, a debounce that accepts a
lone key after 1 ms (6 ms when its row has two or more) and keeps a released key 30 ms, the held bitmap, the
last-reported state, and one event per change from the highest changed bit, each through the same key handler as an
op-8 broadcast. So a cleared idle bit gives the key-down with the held bit set and, put back, the key-up. The key
handler: DRUM / PERC / BASS toggle that layer's mute byte (`sr18_keys.MUTES` + layer) when MUTE's bit is held, else
select the layer (Setup byte 0); MUTE does nothing itself; INC / DEC (and the PAGE keys) move `tempo` by one while TAP
is held; REC toggles `rec_ready` only when REC's own bit is held; INC, DEC and the PAGE keys repeat when held past
400 ms (then every 100 ms). The sim runs the matrix at every message it takes and on `settle()`. Host rules (raise
when strict, else recorded): a poke of the raw rows, the held bitmap, the last-reported state or idle bytes 6-7; an
idle-byte change less than 10 ms after a key went down or 40 ms after one was let go.

The bank latch is honoured as on the unit: the v1 stub's NOR ops take a bank-relative offset, applied to whichever
bank is latched when the call runs, and a Note On re-latches the bank (`note_bank`), as playing a sample does.

Both stubs run: v1 (`FLASHWRITE`, called at FW_CODE) as above, and v2 (`FLASHWRITE_V2`, called at FW_CODE_V2;
UNTESTED ON A UNIT, so what the sim does is what the stub's source and its instruction-level simulation say, not
what a unit was seen to do): NOR offsets are absolute, the stub latches the bank itself and leaves the latch at
`shadow_bank` (the bank the app's mapper believes is latched), a note cannot move its ops, and it answers with its
own error codes: an erase, program or copy below 0x80000, past 32 MB or across a bank is refused (E_RANGE) and a
misaligned one too (E_ALIGN), touching nothing; v1's ops 1 and 2 give E_OP; `dma_stuck` makes a NOR op give
E_BUSY (the sample DMA never stopped) with nothing touched.

`product="xr20"` is an Akai XR20 (same board, same app): the app's product byte (`sr18.PRODUCT_BYTE`) reads 1 and
the monitor's replies carry the XR20 header `F0 47 6E 08` (V2.07 as built replies with the SR-18 header on both
products; the sim answers with the product's own so a host can tell them apart in tests). Untested on a unit.

`os="1.02"` is a stock unit: it ignores the monitor command and answers nothing. `os="auto"` decides at each power
on from the version string in the app image (NOR 0x62AF4: "V2.07" answers, anything else is silent), so a sim
flashed with V2.07 through the boot loader starts answering after `power_cycle()`.

A peek reply carries no checksum, so a byte garbled on the line arrives as data: `garble(nor_off)` flips one byte
of the next peek reply that covers that NOR offset (once), as a test of `dump_rom`'s on-unit check.

Deterministic: nothing sleeps. `clock` (a `SimClock` unless given) advances by each message's time on a
31250-baud line and by `op_seconds` per stub op, and by `timeout` when `recv` finds nothing, so a test can give
the writer this clock in place of `time` and read off how long a job would take on the wire (an estimate; the
unit's own processing time is not modelled unless `op_seconds` says so).
"""
from __future__ import annotations

import hashlib
import struct

from . import sr18 as S
from . import sr18_keys as K
from . import sr18_writer as W

NOR_BYTES = S.FLASH_NUM_BANKS * S.FLASH_BANK_BYTES        # 32 MB
SF_BYTES = 0x100000                                       # the serial flash (user memory), 1 MB
RAM_BYTES = 0x600000                                      # the RAM modelled as bytes; above it, a sparse map
PLAYING_TEXT = "BEAT 001"                                  # the sim's screen while running (a model, see _show)
APP_AT = 0x20000                                          # the app image's NOR offset (the stock update's first block)
VERSION_AT = APP_AT + 0x42AF4                             # the version string in the app ("V2.07" on ours)
BOOT_LOADER_END = APP_AT                                  # NOR below this is the boot loader
WEDGE_POKES = (0x200210, 0x200240)                        # a store here stopped the monitor (19 Dec 2026, measured)
FILESYS_AT = 0x00430000                                   # where the sim puts the filesystem record FILESYS_PTR names
UPDATE_HEADER = (0x00, 0x00, 0x0E, 0x2D, 0x03)            # sr18_download.HEADER
BAUD = 31250
FOOTSWITCH_AT_BOOT = 0x00                                 # idle byte 6: the footswitch state at power-on (a model)
ACCEPT_LONE, ACCEPT_MULTI, RELEASE_HOLD = 0.001, 0.006, 0.030   # the debounce (read from the code)
REPEAT_FIRST, REPEAT_EVERY = 0.4, 0.1                     # auto-repeat of INC, DEC and the PAGE keys (inferred)
MIN_AFTER_DOWN, MIN_AFTER_UP = 0.010, 0.040              # host rule: the wait after an idle flip / restore


class SimRuleBroken(RuntimeError):
    """The host broke a rule the unit enforces by wedging (or a host rule the sim checks); raised when strict."""


class SimClock:
    """A virtual clock with the two calls the writer uses from `time`: `monotonic()` and `sleep(seconds)`."""

    def __init__(self, t: float = 0.0):
        self.t = t

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += max(seconds, 0.0)

    advance = sleep


class SimSR18:
    """A simulated SR-18 (or XR20: `product`) Port. Attributes worth reading in a test: `nor` (bytearray, 32 MB),
    `sf` (bytearray, 1 MB), `ram` (bytearray), `bank` (latched NOR bank), `mode` ("app" | "download"), `os`,
    `product`, `wedged` (None or why),
    `violations` (every rule broken), `fn_calls` ([(fn, a, b)] run through stub op 8), `poked` ([(addr, n)] wire
    pokes), `transcript` ([("in"|"out", bytes)] when `record`), and in download mode `download_state`
    ("ready" | "csum" | "overflow") and `download_bytes` (the loader's kB counter, in bytes)."""

    MON_VER, MON_SIG = S.FakeSR18.MON_VER, S.FakeSR18.MON_SIG

    def __init__(self, os: str = "V2.07", nor=None, sf=None, *, strict: bool = True, run: int = W.RUN,
                 clock=None, op_seconds=None, record: bool = False, screen: str = "Rock 1", note_bank: int = 0x10,
                 thru: bool = False, duplicate: bool = False, product: str = "sr18"):
        if product not in S.PRODUCTS:
            raise ValueError(f"product is one of {sorted(S.PRODUCTS)}")
        self.product = product
        self.os_setting = os
        self.nor = bytearray(b"\xff") * NOR_BYTES
        if nor is not None:
            self.nor[:len(nor)] = nor
        self.sf = bytearray(b"\xff") * SF_BYTES if sf is None else bytearray(sf)
        self.strict, self.run_max = strict, run
        self.clock = clock if clock is not None else SimClock()
        self.op_seconds = dict(op_seconds or {})
        self.record, self.transcript = record, []
        self.screen_text, self.note_bank = screen, note_bank
        self.thru, self.duplicate = thru, duplicate
        self.calls: dict[int, int] = {}            # call target -> d0, for targets the sim does not model
        self.violations: list[str] = []
        self.fn_calls: list[tuple[int, int, int]] = []
        self.poked: list[tuple[int, int]] = []
        self.garbles: list[int] = []               # NOR offsets whose next peek reply is garbled (once each)
        self._factory = {"drums": 10, "perc": 10, "bass": 1}
        self.shadow_bank = 0                       # the latch the app's own mapper believes in (v2 puts it back)
        self.dma_stuck = False                     # v2: MDMA0 never stops, so its NOR ops answer E_BUSY
        self._stored: dict[str, int] = {}          # the Setup as save_setup wrote it
        self.power_cycle()

    # -- power
    def power_cycle(self, hold: str | None = None) -> None:
        """Power off and on: RAM is lost (the stub must be loaded again), the latch is bank 0, the Setup reloads
        from its saved copy. `hold="REC"` enters the boot loader's Download Ready instead of the app."""
        self.ram = bytearray(RAM_BYTES)
        self.mem: dict[int, int] = {}
        self.bank, self.pokes_since_call, self.wedged = 0, 0, None
        self._out: list[bytes] = []
        self.ram[W.FILESYS_PTR:W.FILESYS_PTR + 4] = struct.pack("<I", FILESYS_AT)
        self.ram[FILESYS_AT + 4:FILESYS_AT + 8] = struct.pack("<I", len(self.sf) // 64)
        self.ram[W.CUR_PLAYER:W.CUR_PLAYER + 4] = struct.pack("<I", 1)
        self.ram[W.SONG_MGR:W.SONG_MGR + 4] = struct.pack("<I", 2)
        self._show()
        for name in S.LAYERS:
            self.ram[S.channel_addr(name)] = self._stored.get(name, self._factory[name])
        self.ram[S.PRODUCT_BYTE] = 1 if self.product == "xr20" else 0     # the app's start-up product probe
        self.ram[K.RAW:K.RAW + 8] = bytes([0xFF] * K.ROWS + [FOOTSWITCH_AT_BOOT, 0])
        self.ram[K.IDLE:K.IDLE + 8] = self.ram[K.RAW:K.RAW + 8]
        self.ram[K.MUTES:K.MUTES + 3] = bytes(3)
        self._since: dict[int, float] = {}        # key bit -> when it last changed (raw or idle)
        self._down = 0                             # the debounced held bits (48)
        self._reported = 0                         # the last reported state
        self._repeats: dict[int, int] = {}         # auto-repeat key bit -> repeats sent so far
        self._idle_change = None                   # (time, "down" | "up") of the host's last idle-byte change
        self.key_events: list[tuple[int, str]] = []
        self.tempo, self.rec_ready = 120, False
        self.mode = "download" if hold == "REC" else "app"
        self.download_state, self.download_bytes = "ready", 0
        self.os = self.os_setting
        if self.os == "auto":
            self.os = "V2.07" if bytes(self.nor[VERSION_AT:VERSION_AT + 5]) == b"V2.07" else "1.02"

    reboot = power_cycle

    def _show(self) -> None:
        """The screen buffer as the sim draws it: `screen_text` while stopped, PLAYING_TEXT while running. A model
        for tests, not the unit's own layout (only its first 16 characters have been read on a unit)."""
        text = PLAYING_TEXT if self.ram[W.RUNNING] else self.screen_text
        self.ram[W.SCREEN:W.SCREEN + 24] = text.encode("latin1")[:24].ljust(24, b" ")

    def _run(self, on: bool) -> None:
        self.ram[W.RUNNING] = 1 if on else 0
        self._show()

    def garble(self, nor_off: int) -> None:
        """Flip one byte of the next peek reply that covers NOR `nor_off` (the NOR itself is unchanged)."""
        self.garbles.append(nor_off)

    def relatch(self, bank: int) -> None:
        """What playing a sample does to the NOR latch: point it at another bank."""
        self.bank = bank

    # -- the Port
    def send(self, msg) -> None:
        msg = bytes(msg)
        self._log("in", msg)
        self.clock.advance(len(msg) * 10 / BAUD)
        if self.thru:
            self._emit(msg)
        if self.wedged:
            return
        if self.mode == "download":
            self._download(msg)
            return
        self._scan()
        if len(msg) == 3 and msg[0] & 0xF0 == 0x90 and msg[2]:
            self.relatch(self.note_bank)
            return
        p = S.parse(msg)
        if p is None or self.os != "V2.07":       # stock: the parser rejects 0x08 and nothing comes back
            return
        op, pl = p
        if op == S.PING:
            self._reply(S.PING | S.REPLY, [self.MON_VER, self.MON_SIG])
        elif op == S.PEEK and len(pl) >= 7:
            a, n = S.from_v7(pl[0:5]), S.from_v7(pl[5:7])
            if a + max(n, 1) > S.CORE_MMR_LO:
                return self._break(f"peek {a:#x}: the core MMRs halt the unit", wedge=True)
            self._reply(S.PEEK | S.REPLY, [*pl[0:7], *S.nibbles(self._garbled(a, self._read(a, n)))])
        elif op == S.POKE and len(pl) >= 7:
            self._poke(pl)
        elif op == S.CALL and len(pl) >= 5:
            self.pokes_since_call = 0
            d0 = self._call(S.from_v7(pl[0:5]))
            if d0 is not None:
                self._reply(S.CALL | S.REPLY, S.v7(d0 & 0xFFFFFFFF, 5))
        else:
            self._reply(S.ERROR, [op])

    def recv(self, timeout: float = 0):
        if self._out:
            m = self._out.pop(0)
            self.clock.advance(len(m) * 10 / BAUD)
            return m
        if timeout:
            self.clock.advance(timeout)
        return None

    # -- checks for tests and vectors
    def nor_sha256(self) -> str:
        return hashlib.sha256(self.nor).hexdigest()

    def sf_sha256(self) -> str:
        return hashlib.sha256(self.sf).hexdigest()

    def running(self) -> bool:
        return self.ram[W.RUNNING] != 0

    # -- internals
    def _log(self, way, msg):
        if self.record:
            self.transcript.append((way, msg))

    def _emit(self, msg):
        self._out.append(msg)
        self._log("out", msg)

    def _reply(self, op, payload=()):
        m = bytes(S.frame(op, payload, self.product))
        self._emit(m)
        if self.duplicate:
            self._emit(m)

    def _break(self, why: str, wedge: bool) -> None:
        self.violations.append(why)
        if wedge:
            self.wedged = why
        if self.strict:
            raise SimRuleBroken(why)

    def _read(self, addr: int, n: int) -> bytes:
        if S.FLASH_WINDOW <= addr < S.FLASH_WINDOW + S.FLASH_BANK_BYTES:
            o = self.bank * S.FLASH_BANK_BYTES + addr - S.FLASH_WINDOW
            return bytes(self.nor[o:o + n]) + b"\xff" * max(0, o + n - NOR_BYTES)
        if addr + n <= RAM_BYTES:
            return bytes(self.ram[addr:addr + n])
        return bytes(self.ram[addr + i] if addr + i < RAM_BYTES else self.mem.get(addr + i, 0) for i in range(n))

    def _garbled(self, addr: int, data: bytes) -> bytes:
        if not self.garbles or not S.FLASH_WINDOW <= addr < S.FLASH_WINDOW + S.FLASH_BANK_BYTES:
            return data
        o = self.bank * S.FLASH_BANK_BYTES + addr - S.FLASH_WINDOW
        for g in self.garbles:
            if o <= g < o + len(data):
                self.garbles.remove(g)
                data = bytearray(data)
                data[g - o] ^= 0x01
                return bytes(data)
        return data

    def _write_ram(self, addr: int, data: bytes) -> None:
        if addr + len(data) <= RAM_BYTES:
            self.ram[addr:addr + len(data)] = data
        else:
            for i, b in enumerate(data):
                if addr + i < RAM_BYTES:
                    self.ram[addr + i] = b
                else:
                    self.mem[addr + i] = b

    def _poke(self, pl) -> None:
        a, n = S.from_v7(pl[0:5]), S.from_v7(pl[5:7])
        data = S.from_nibbles(pl[7:7 + 2 * n])
        if a + max(len(data), 1) > S.CORE_MMR_LO:
            return self._break(f"poke {a:#x}: the core MMRs halt the unit", wedge=True)
        if a < WEDGE_POKES[1] and a + len(data) > WEDGE_POKES[0]:
            return self._break(f"poke {a:#x}: live app code at {WEDGE_POKES[0]:#x}; the monitor stops", wedge=True)
        if any(a < hi and a + len(data) > lo for lo, hi in (W.APP_DATA, W.APP_DATA_MIRROR)):
            self._break(f"poke {a:#x}+{len(data)}: the app's data block {W.APP_DATA[0]:#x}-{W.APP_DATA[1]:#x} "
                        f"or its mirror (live switch tables); a page opened later freezes the unit", wedge=False)
        if a < K.KEY_BLOCK[1] and a + len(data) > K.KEY_BLOCK[0]:
            self._key_poke(a, data)
        in_stub = any(st.at <= a and a + len(data) <= st.at + len(st.code) for st in (W.V1, W.V2))
        in_idle = K.IDLE <= a and a + len(data) <= K.IDLE + K.ROWS
        if not in_stub and not in_idle and a != S.FLASH_BANK_LATCH:
            self.pokes_since_call += 1
            if self.pokes_since_call > self.run_max:            # recorded; the unit stores it and answers
                self._break(f"poke {a:#x}: {self.pokes_since_call} pokes without a call (at most {self.run_max})",
                            wedge=False)
        self.poked.append((a, len(data)))
        if a == S.FLASH_BANK_LATCH:
            self.bank = (int.from_bytes(data[:2], "little") >> 8) % S.FLASH_NUM_BANKS
        elif not (0xFFC00000 <= a or 0x20000000 <= a <= 0x2FFFFFFF):     # MMRs and flash windows: dropped
            self._write_ram(a, data)
        self._reply(S.POKE | S.REPLY, [*pl[0:5], sum(data) & 0x7F])

    def _call(self, target: int):
        """d0 of a monitor `call`, or None when the unit stops answering."""
        if target == S.SAVE_SETUP:
            self._stored = {name: self.ram[S.channel_addr(name)] for name in S.LAYERS}
            return 0
        stub = {W.FW_CODE: W.V1, W.FW_CODE_V2: W.V2}.get(target)
        if stub is None:
            return self.calls.get(target, 0)
        if bytes(self.ram[stub.at:stub.at + len(stub.code)]) != stub.code:
            self._break("called the stub before it was loaded: the unit crashes", wedge=True)
            return None
        code, off, src, n = struct.unpack("<IIII", self.ram[W.FW_PARAMS:W.FW_PARAMS + 16])
        self.clock.advance(self.op_seconds.get(code, 0.0))
        return self._stub(code, off, src, n) if stub is W.V1 else self._stub_v2(code, off, src, n)

    def _stub_v2(self, code: int, off: int, src: int, n: int):
        """One FLASHWRITE_V2 op, as its source runs it: absolute NOR offsets, its own latch (left at the app's
        shadow), refusals before anything is touched."""
        if code == W.OP_VERSION:
            return W.V2_SIG
        if code in (1, 2):
            return W.E_OP
        if code not in (W.OP_ERASE, W.OP_PROGRAM_BUF, W.OP_COPY, W.OP_NOR_HASH):
            return self._stub(code, off, src, n) if code in (W.OP_HASH, W.OP_SF_WRITE, W.OP_SF_READ, W.OP_CALL) else 0
        if code == W.OP_ERASE:
            n = W.SECTOR
        if (code == W.OP_ERASE and off % W.SECTOR) or (code == W.OP_PROGRAM_BUF and (off | n) % 32) or \
                (code in (W.OP_COPY, W.OP_NOR_HASH) and n % 2):
            return W.E_ALIGN
        floor = 0 if code == W.OP_NOR_HASH else W.SOUNDROM_LO
        if off < floor or off + n > NOR_BYTES or off % W.BANK + n > W.BANK:
            return W.E_RANGE
        if self.dma_stuck:
            return W.E_BUSY
        self.bank = off // W.BANK                       # latched by the stub, interrupts masked: no note moves it
        try:
            if code == W.OP_ERASE:
                self.nor[off:off + W.SECTOR] = b"\xff" * W.SECTOR
            elif code == W.OP_PROGRAM_BUF:
                self.nor[off:off + n] = bytes(x & y for x, y in zip(self.nor[off:off + n], self._read(src, n)))
            elif code == W.OP_COPY:
                self._write_ram(src, bytes(self.nor[off:off + n]))
            else:
                return W.hash16(bytes(self.nor[off:off + n]))
            return 0
        finally:
            self.bank = self.shadow_bank

    def _stub(self, code: int, off: int, src: int, n: int):
        """One FLASHWRITE op, as the stub runs it (NOR offsets relative to the latched bank)."""
        base = self.bank * S.FLASH_BANK_BYTES + off
        if code in (W.OP_ERASE, W.OP_PROGRAM_BUF) and base < W.SOUNDROM_LO:
            self._break(f"stub op {code} at NOR {base:#x}: below the sound ROM", wedge=False)
            return 0
        if code == W.OP_ERASE:
            s = base // W.SECTOR * W.SECTOR
            self.nor[s:s + W.SECTOR] = b"\xff" * W.SECTOR
        elif code == W.OP_PROGRAM_BUF:                     # NOR programming only clears bits
            self.nor[base:base + n] = bytes(x & y for x, y in zip(self.nor[base:base + n], self._read(src, n)))
        elif code == W.OP_COPY:
            self._write_ram(src, bytes(self.nor[base:base + n]))
        elif code == W.OP_HASH:
            return W.hash16(self._read(src, n & ~1))
        elif code == W.OP_SF_WRITE:
            if n & W.FILL:
                n &= ~W.FILL
                self.sf[off:off + n] = self._read(src, W.SF_PAGE) * (n // W.SF_PAGE)
            else:
                self.sf[off:off + n] = self._read(src, n)
        elif code == W.OP_SF_READ:
            self._write_ram(src, bytes(self.sf[off:off + n]))
        elif code == W.OP_CALL:
            return self._fn(off, src, n)
        return 0

    def _fn(self, fn: int, a: int, b: int):
        """A firmware function run through stub op 8: the panel's routines the writer uses."""
        self.fn_calls.append((fn, a, b))
        if fn == W.BROADCAST and a in (W.KEY_DOWN, W.KEY_UP):
            if b in W.REFUSED_KEYS:
                self._break(f"key code {b} posted: the unit freezes", wedge=True)
                return None
            self._key(b, a == W.KEY_DOWN)
        elif fn in (W.START, W.CONTINUE):
            self._run(True)
        elif fn == W.STOP:
            self._run(False)
        elif fn == S.SAVE_SETUP:
            self._call(S.SAVE_SETUP)
        return 0

    # -- the key matrix
    def finger(self, key, down: bool = True) -> None:
        """A finger on (or off) a key: its raw row bit, as the scan interrupt would read it."""
        code = K.code_of(key) if not isinstance(key, int) else key
        r, c = K.where(code)
        self._scan()
        if down:
            self.ram[K.RAW + r] &= ~(1 << c) & 0xFF
        else:
            self.ram[K.RAW + r] |= 1 << c
        self._since[code - 1] = self.clock.monotonic()

    def settle(self, seconds: float = 0.1) -> None:
        """Let `seconds` pass with no message (the main loop keeps running): pending key events go out."""
        self.clock.advance(seconds)
        self._scan()

    def held_bitmap(self) -> int:
        return self._down

    def _pressed(self) -> int:
        bits = 0
        for r in range(K.ROWS):
            bits |= ((self.ram[K.RAW + r] ^ self.ram[K.IDLE + r]) & 0xFF) << (8 * r)
        return bits

    def _scan(self) -> None:
        """The debounce, the held bitmap and the events, up to now."""
        if self.wedged or self.mode != "app":
            return
        now = self.clock.monotonic()
        pressed = self._pressed()
        for bit in range(8 * K.ROWS):
            m = 1 << bit
            since = self._since.get(bit, -1.0)
            if pressed & m:
                row = (pressed >> (bit // 8 * 8)) & 0xFF
                need = ACCEPT_MULTI if row & (row - 1) else ACCEPT_LONE
                if not self._down & m and now - since >= need:
                    self._down |= m
            elif self._down & m and now - since >= RELEASE_HOLD:
                self._down &= ~m
        for r in range(K.ROWS):
            self.ram[K.BITMAP + r] = (self._down >> (8 * r)) & 0xFF
        while self._reported != self._down:
            bit = (self._reported ^ self._down).bit_length() - 1    # the highest changed bit first
            m = 1 << bit
            self._reported ^= m
            self.ram[K.REPORTED + bit // 8] = (self._reported >> (bit // 8 * 8)) & 0xFF
            self._repeats.pop(bit, None)
            self._key(bit + 1, bool(self._reported & m))
        for bit in [b for b in range(8 * K.ROWS) if self._reported >> b & 1 and b + 1 in K.AUTO_REPEAT]:
            held = now - self._since.get(bit, now)
            want = 0 if held < REPEAT_FIRST else int((held - REPEAT_FIRST) / REPEAT_EVERY) + 1
            while self._repeats.get(bit, 0) < want:
                self._repeats[bit] = self._repeats.get(bit, 0) + 1
                self._key(bit + 1, True)

    def _held(self, code: int) -> bool:
        return bool(self._down >> (code - 1) & 1)

    def _key(self, code: int, down: bool) -> None:
        """One key event, as the app's handlers take it (only what the tests need)."""
        self.key_events.append((code, "down" if down else "up"))
        if not down:
            return
        if code == K.KEYS["SONG"]:
            self.ram[W.CUR_PLAYER:W.CUR_PLAYER + 4] = self.ram[W.SONG_MGR:W.SONG_MGR + 4]
        elif code == K.KEYS["PLAY"]:                        # PLAY (PAUSE): toggles play and pause
            self._run(not self.ram[W.RUNNING])
        elif code == K.KEYS["STOP"]:
            self._run(False)
        elif code in K.LAYER_KEYS:
            layer = K.LAYER_KEYS[code]
            if self._held(K.KEYS["MUTE"]):                   # MUTE held: that layer's mute toggles
                self.ram[K.MUTES + layer] ^= 1
            else:                                            # else the layer is selected
                self.ram[S.SETUP_BASE] = layer
        elif code in K.AUTO_REPEAT and self._held(K.KEYS["TAP"]):
            self.tempo += 1 if code in (K.KEYS["INC"], K.KEYS["PAGE_RIGHT"]) else -1
        elif code == K.KEYS["REC"] and self._held(code):     # REC acts only with its own bit held
            self.rec_ready = not self.rec_ready

    def _key_poke(self, a: int, data: bytes) -> None:
        """A poke into the key block: only idle bytes 0-5 are the host's, and only with the waits kept."""
        now = self.clock.monotonic()
        for i, b in enumerate(data):
            at = a + i
            if not K.IDLE <= at < K.IDLE + K.ROWS:
                what = ("the raw rows (the scan interrupt's)" if at < K.IDLE else "idle byte 6-7 (footswitch / 00)"
                        if at < K.BITMAP else "the held bitmap" if at < K.REPORTED else "the last-reported state")
                self._break(f"poke {at:#x}: {what}; only idle bytes 0-5 are pressed", wedge=False)
                continue
            old = self.ram[at]
            if b == old:
                continue
            if self._idle_change is not None:
                t, kind = self._idle_change
                need = MIN_AFTER_DOWN if kind == "down" else MIN_AFTER_UP
                if now - t < need - 1e-9:
                    self._break(f"idle byte {at:#x} changed {1000 * (now - t):.1f} ms after a key went "
                                f"{kind} (at least {need * 1000:.0f} ms)", wedge=False)
            self._scan()
            for c in range(8):
                if (old ^ b) >> c & 1:
                    self._since[(at - K.IDLE) * 8 + c] = now
            self._idle_change = (now, "down" if b & ~old & 0xFF == 0 and old & ~b else "up")

    # -- the boot loader (Download Ready)
    def _download(self, msg: bytes) -> None:
        """One update / recovery block, as the loader takes it: checksum-gated (a bad one hangs it), the 128 KB
        sector erased when the block starts on a sector boundary, then the bytes programmed. A block that runs
        into a new sector part-way erases it too (the loader erases when one of its 32-byte pages starts on a 128 KB
        boundary: V2.07's messages 682 and 1365; seen on a unit, 25 Dec 2026). Not modelled: the bytes it drops
        during an erase with no wait after the block, and the rare misjudged erase that skips a block."""
        if self.download_state != "ready":
            return                                        # hung: it takes nothing more until a power cycle
        if len(msg) < 8 or msg[0] != 0xF0 or msg[-1] != 0xF7 or tuple(msg[1:6]) != UPDATE_HEADER:
            return
        payload = msg[6:-1]
        if (7 * len(payload)) % 8:
            self.download_state = "csum"                  # a zero-padded short stream mis-decodes
            return
        acc = nbits = 0
        raw = bytearray()
        for g in payload:
            acc = (acc << 7) | (g & 0x7F)
            nbits += 7
            if nbits >= 8:
                nbits -= 8
                raw.append((acc >> nbits) & 0xFF)
                acc &= (1 << nbits) - 1
        data_len = len(raw) - 11
        if data_len > 192:
            self.download_state = "overflow"              # overruns the receive buffer: the counter shows 0k
            return
        x = 0
        for b in raw[:-1]:
            x ^= b
        if data_len < 0 or x != raw[-1]:
            self.download_state = "csum"
            return
        addr = struct.unpack("<I", raw[data_len:data_len + 4])[0]
        if addr < BOOT_LOADER_END:
            self.violations.append(f"download at NOR {addr:#x}: the boot loader's own sectors")
        for b in range(-(-addr // W.SECTOR) * W.SECTOR, addr + data_len, W.SECTOR):
            self.nor[b:b + W.SECTOR] = b"\xff" * W.SECTOR     # a sector the block starts on or runs into
        end = min(addr + data_len, NOR_BYTES)
        self.nor[addr:end] = bytes(p & q for p, q in zip(self.nor[addr:end], raw[:data_len]))
        self.download_bytes += data_len
