"""PyraOS 4.03-M3: build the firmware image from the reader's own stock Squarp PyraOS 4.03.

PyraOS 4.03-M3 is stock PyraOS 4.03 plus a small SysEx monitor (PEEK/POKE/CALL/SET_FLAGS), over USB and MIDI IN, and
two passive tees (KEY_DUP, SD_DUP); the start-up and INFO screens say 4.03-M3 — see the write-up at
https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/pyramid/pyraos-4.03-m3.md .

This module holds only the added code (our own, assembled Thumb-2), the five splice branches, the addresses they go
to, and SHA-256 hashes. It needs your own copy of Squarp's 4.03 `PyraOs.bin`; it refuses anything that is not
byte-for-byte that build, and checks its own result. No Squarp code is distributed here.
"""

import hashlib

BASE = 0x08010000                # the image is linked here; file offset = address - BASE
BLOB_VMA = 0x0809B000            # the added code is appended at this address, in erased flash
PAD_TO = BLOB_VMA - BASE         # pad the stock image to here with 0xFF, then append the blob
STOCK_LEN = 567504               # stock ends at 0x0809A8D0
STOCK_SHA256 = "d81eb2e7be582c41dd7ede38075c4cb47e3dcc6e9ad085bba9c0273255266472"   # Squarp PyraOS 4.03
RESULT_SHA256 = "1561fb094ce0d97efa35532d9303e5a321c4966601343b7bd47c2e222f90e9c9"  # PyraOS 4.03-M3
RESULT_LEN = 570672

# The assembled added code (1328 bytes), position-independent Thumb-2 from pyraos-4.03-m3.s (its asm source is in
# the write-up above). Its entry (the RX veneer) is at offset 0; the other four veneers follow.
BLOB = bytes.fromhex(
    "c0b201b503e0342e30332d4d330000f042f801f1100100f056f8bde80140f028"
    "40f28133c0f60703184700f00f0aaaf1040abaf1030f04d8baf1010f08d1f82f"
    "06d39ef800004ef6b57ac0f6060a50472de90f5000f01ff8384600f034f8baf1"
    "010f11d04ff20001c1f20001304600f02af8baf1020f07d04ff20001c1f20001"
    "9df8040000f01ff8bde80f504ef6f97ac0f6060a50474ff20001c1f2000144f6"
    "3252c5f259020b6a93420bd005b400203c23c8501b1ffcd581f8000381f81003"
    "05bc0a627047f8282bd28a78f02829d0002a26d0f72857d080286cd2012a24d0"
    "022a27d0102a34d0532a34d0cb78542a0cbf4ff00f0c4ff0070c63455bd25a1c"
    "ca700522b3fbf2f301eb83035a6840eac2125a604a8840f252739a4201d15322"
    "8a70704701228a7070477d2843d102228a707047102805d0502803d0522801d0"
    "542838d10022ca704a608a60ca6088707047487070478b68002be2d04a7b002a"
    "04d102010a7301224a7370475b1e8b6000224a730a7b00f00f0040ea02004b68"
    "5a1c4a60187070474a8840f250739a4214d040f654739a420dd191f80023002a"
    "09d101f540734a685a608a689a60ca68da6001221a7000228a7070472de9f042"
    "894600228a704e688d68102d88bf10256800001d00f03af9f02000f059f97d20"
    "00f056f9512000f053f90024ac4204d2305d00f020f9641cf8e7f72000f048f9"
    "bde8f0822de90f4200f013f808d1894600f01af809f1100900f016f800f040f8"
    "bde80f422de9f04f4af6d523c0f6010318474ff20001c1f2000144f63252c5f2"
    "59020b6a9342704710b509f540742278002a24d0d4f804c0a068e16800222270"
    "4cf0010ce04704460c2000f0eff8f02000f00ef97d2000f00bf9552000f008f9"
    "200e00f0d8f8200c00f0d5f8200a00f0d2f8204600f0cff8f72000f0f9f810bd"
    "2de9f0474ff20004c1f20004656aa66ab54253d0eff3108772b64bf6387ac1f2"
    "000a9af81211032901d0a56244e040f62011c5f200010968002906d594f83810"
    "491c84f83810642936d3002384f83830994604eb8601d1f8002104eb03010a64"
    "761c06f07f061b1d02f00f02042a1cbf9946b0463c2b01d0ae42ead1b9f1000f"
    "1cbf4b464646a6621d46504681214df64b5cc0f6060ce04740f62811c5f20001"
    "01220a605046812104f140022b464df6df3cc0f6060ce04787f31088bde8f087"
    "2de90f42fff765ff08d18946dde9002300f00df809f1100900f009f8bde80f42"
    "2de9f04f4cf2ed73c0f60203184799f80100c00716d508b5082000f057f8f020"
    "00f076f87d2000f073f8212000f070f8104600f040f8184600f03df8f72000f0"
    "67f808bd70472de93f42fff732ff0bd18946dde901451e2d88bf1e2500f00df8"
    "09f1100900f009f8bde83f422de9f04f4bf2c55cc0f6060c604799f801008007"
    "e0d508b56800001d00f020f8f02000f03ff87d2000f03cf8412000f039f80022"
    "aa4204d2a05c00f006f8521cf8e7f72000f02ef808bd10b50446c4f3031000f0"
    "27f804f00f0000f023f810bd0eb54ff20001c1f20001894519d1eff3108272b6"
    "ca62801c0323b0fbf3f04a6a8b6ad21a02f07f02121800234b6381f830307f2a"
    "03d94a8e521c4a86012381f831300ebd2de90f504ff20001c1f20001894506d0"
    "40f2fd43c0f607039847bde80f9091f8302001eb020383f83400521cf72806d0"
    "032a03d081f83020bde80f900022121d91f83130002b0bd14b6b42ea03224b6a"
    "01eb830cccf800215b1c03f07f034b62002381f830304b63f72802d1cb6a83f3"
    "1088bde80f9000bf707972616f732076657273696f6e3a20256440253032642d"
    "6d330000256440253032642d6d330000"
)

# Five 4-byte splices, then three changes of data. At each splice the stock instruction(s) are replaced by `b.w` into a veneer, which runs the
# displaced instruction(s) and returns. (address, expected stock bytes, the b.w bytes we write).
SPLICES = [
    (0x0806EFB0, "9ef80000", "2cf03bb8"),   # USB receive callback, per event (displaces ldrb.w r0,[lr])
    (0x0807037C, "c0b2f028", "2af040be"),   # MIDI IN interrupt (displaces uxtb r0,r0 ; cmp r0,#0xf0)
    (0x0801AAD0, "2de9f04f", "80f098bb"),   # panel scan task: runs CALLs, sends USB replies (displaces the prologue)
    (0x0802C7E8, "2de9f04f", "6ef0babd"),   # panel-key dispatch (KEY_DUP tee; also the key-inject entry)
    (0x0806B5C0, "2de9f04f", "2ff001bf"),   # f_write (SD_DUP tee)
    (0x08051AA4, "10900808", "08b50908"),   # the INFO screen's version line: our format text
    (0x0802B894, "20900808", "24b50908"),   # the start-up screen's version: our format text
    (0x0802B870, "1822", "2422"),   # the box behind it, 12 pixels wider
]


class FirmwareError(RuntimeError):
    pass


def build_image(stock: bytes) -> bytes:
    """Return the PyraOS 4.03-M3 image for a stock 4.03 `PyraOs.bin` (bytes). Raises FirmwareError unless `stock`
    is byte-for-byte Squarp's 4.03 and the result matches the expected SHA-256."""
    if hashlib.sha256(stock).hexdigest() != STOCK_SHA256:
        raise FirmwareError("this is not stock Squarp PyraOS 4.03 (its SHA-256 differs)")
    img = bytearray(stock)
    assert len(BLOB) == 1328 and len(img) == STOCK_LEN
    for addr, exp, new in SPLICES:
        off = addr - BASE
        n = len(new) // 2
        if img[off:off + n].hex() != exp:
            raise FirmwareError(f"unexpected bytes at {addr:#010x}")
        img[off:off + n] = bytes.fromhex(new)
    img += b"\xff" * (PAD_TO - len(img))
    img += BLOB
    if hashlib.sha256(img).hexdigest() != RESULT_SHA256:
        raise FirmwareError("internal error: the result is not the expected PyraOS 4.03-M3 image")
    return bytes(img)


def build_file(stock_path: str, out_path: str) -> int:
    """Read a stock image, write the 4.03-M3 image, return its length."""
    with open(stock_path, "rb") as f:
        img = build_image(f.read())
    with open(out_path, "wb") as f:
        f.write(img)
    return len(img)


FLASH_HELP = """\
Flashing PyraOS 4.03-M3 (reversible):
  1. Keep your stock PyraOs.bin — it is your way back.
  2. Copy the built image onto a FAT32 SD card as `PyraOs.bin` (the updater only looks for that name).
  3. Power the Pyramid on holding the menu encoder; wait a few seconds.
  4. The start-up and INFO screens say 4.03-M3. Switch off and on once more, or its USB port may not appear.
  5. Confirm over MIDI: `jtx-remote --port NAME pyramid ping`.
To revert, flash your stock PyraOs.bin the same way. The SD updater runs in the boot loader (before the app),
so a dead app is always re-flashable."""
