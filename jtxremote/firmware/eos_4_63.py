"""EOS 4.63: build the firmware installer image from the reader's own stock E-mu EOS 4.62 (Classic) OS floppy
image.

EOS 4.63 is E-mu's last Classic OS, EOS 4.62 (for the E6400 and its E4 siblings), plus a small SysEx monitor
(peek / poke / call) and four RAM hooks — see the write-up at
https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/e6400/eos-4.63.md .

This module holds only the added bytes (our own, assembled 68k), the addresses they go to, and SHA-256 hashes. It
needs your own copy of E-mu's 4.62 OS floppy image (`eos462update.img`, 1,474,560 bytes); it refuses anything that
is not byte-for-byte stock 4.62 over the span the boot ROM programs into flash, and checks its own result. No E-mu
code is distributed here. This is the same patch as the reference patcher on the page above.
"""

import hashlib

# The boot ROM copies the first SPAN bytes (header + OS) into flash; file offset = CPU address - 0x10000. The images
# are checked by the SHA-256 of just this span, so a floppy image whose tail past the OS differs is still accepted
# (as the reference patcher does).
SPAN = 0x130000
STOCK_SHA256 = "6f74aa4250d2ff8303acd1fc7ae693d29e83b5474b7e8f50ce7033367b180a3c"   # stock 4.62, first SPAN bytes
RESULT_SHA256 = "3b5202df8993479a67379e4850f2c754130e7aa10947fb0eedea8643c31ac821"  # 4.63, first SPAN bytes
# The whole-file SHA-256 of the output built from E-mu's canonical eos462update.img (informational).
WHOLE_RESULT_SHA256 = "425fafa36acaf3e8cf4a72594ea1cbab722c0d715bdad2803b23aa6a5d2080dc"

# 0x10600-0x107FF: OS vector slots 128-255, unused (all 0xFF) in 4.62. The assembled monitor and gate stubs
# (478 bytes, from eos463.s assembled at 0x10600), 2 spare bytes, then the gate table: 8 longs, zero except
# +0x18 = 0x00F7B510 and +0x1C = 0x00008000 (the reserved RAM block's base and size).
REGION = bytes.fromhex(
    "206f0004102800010c000060671a65120c00006f620c203900ffc3e067042040"
    "4ed04ef9000ed7e44e56ff0048e73030246e0008262e000c47eeff0036fc1821"
    "16f900f065bd36fc5560102a00020c000040640001340c4300046d0001081680"
    "001b00404a0067760c4300096d0000f643ea0008720561000118e188e0882040"
    "102a00025700676a0c43000b6d0000d643ea000a7202610000f843f008ffb3fc"
    "01000000640000be122a00025301670853016756600000ae7278b081620000a6"
    "610000e82400600e10181200e80916c10200000f16c051cafff06000009416fc"
    "0001203c00ffc3e07205610000b0600000804eb90012e4402f032f0a4e90508f"
    "72056100009860000068b1fc00200000650000522200d28106810000000bb283"
    "6e00004261000084240043ea000a244840e7007c0700600e1019e90812190201"
    "000f800110c051cafff04eb90012e44046df70006002d01ab5c866fa0200007f"
    "16c0600c47eeff0516fc007f16ea000216fc00f7200b41eeff0090882f002f08"
    "4eb90011249e508f4cdf0c0c4e5e4e757000ef888021534166f84e751680021b"
    "007fee88534166f44e75720643ea000316d951c9fffc4e75203900ffc3e46016"
    "203900ffc3e8600e203900ffc3ec6006203900ffc3f0670420404ed04e750000"
    "00000000000000000000000000000000000000000000000000f7b51000008000"
)


def _jmp(target: int) -> bytes:
    """68k `jmp target.l`."""
    return bytes.fromhex("4ef9") + target.to_bytes(4, "big")


# (CPU address, bytes). File offset = address - 0x10000.
PATCHES = [
    (0x010004, b"EOS v4.63"),                     # the header name: what About and Device Inquiry report
    (0x0EC6F2, (0x010600).to_bytes(4, "big")),    # the 55 handler's registration now points at the monitor
    (0x010600, REGION),
    (0x111B4E, _jmp(0x0107B8)),                    # hook: MIDI clock F8            -> gate +0x04
    (0x111B14, _jmp(0x0107C0)),                    # hook: Song Position Pointer    -> gate +0x08
    (0x10FCA4, _jmp(0x0107C8)),                    # hook: SysEx 18 21 dd 00/01 kk  -> gate +0x0C
    (0x10A16E, _jmp(0x0107D0)),                    # hook: SysEx 18 21 dd 02 lo hi  -> gate +0x10
    (0x13E264, (0xF83510).to_bytes(4, "big")),     # initial heap base +32 KB: reserves 0xF7B510-0xF8350F
]


class FirmwareError(RuntimeError):
    pass


def _checksum(img) -> int:
    """The boot checksum: the 32-bit sum of the big-endian longs from file offset 0x400 over the header's sector
    count x 512 bytes (stored at offset 0x20; the boot ROM checks it at every boot)."""
    sectors = int.from_bytes(img[0x1C:0x20], "big")
    body = img[0x400:0x400 + sectors * 512]
    return sum(int.from_bytes(body[i:i + 4], "big") for i in range(0, len(body), 4)) & 0xFFFFFFFF


def build_image(stock: bytes) -> bytes:
    """Return the EOS 4.63 installer image for a stock 4.62 OS floppy image (`eos462update.img` bytes). Raises
    FirmwareError unless `stock` is byte-for-byte E-mu's 4.62 over the flashed span and the result matches the
    expected SHA-256."""
    if len(stock) < SPAN or hashlib.sha256(stock[:SPAN]).hexdigest() != STOCK_SHA256:
        raise FirmwareError("this is not a stock EOS 4.62 Classic OS floppy image "
                            f"(the SHA-256 of its first {SPAN:#x} bytes differs)")
    assert len(REGION) == 0x200
    img = bytearray(stock)
    for addr, new in PATCHES:
        off = addr - 0x10000
        img[off:off + len(new)] = new
    img[0x20:0x24] = _checksum(img).to_bytes(4, "big")
    if hashlib.sha256(img[:SPAN]).hexdigest() != RESULT_SHA256:
        raise FirmwareError("internal error: the result is not the expected EOS 4.63 image")
    return bytes(img)


def build_file(stock_path: str, out_path: str) -> int:
    """Read a stock image, write the 4.63 installer image, return its length."""
    with open(stock_path, "rb") as f:
        img = build_image(f.read())
    with open(out_path, "wb") as f:
        f.write(img)
    return len(img)


FLASH_HELP = """\
Flashing EOS 4.63 (reversible):
  1. Keep your stock EOS 4.62 OS floppy image -- it is your way back.
  2. Write the built image raw to a 1.44 MB floppy (dd, or any raw-image writer); read it back and compare.
  3. Boot the sampler from it as for any OS update: it reflashes the OS (the boot block is never rewritten).
  4. Confirm over MIDI: `jtx-remote --port NAME e6400 ping`.
To revert, boot your stock 4.62 OS floppy the same way. The boot loader programs the OS, so a half-written OS is
always re-flashable from a good 4.62 or 4.63 disk. Flash at your own risk."""
