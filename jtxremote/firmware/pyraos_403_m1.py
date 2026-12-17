"""PyraOS 4.03-M1: build the firmware image from the reader's own stock Squarp PyraOS 4.03.

PyraOS 4.03-M1 is stock PyraOS 4.03 plus a small SysEx monitor (PEEK/POKE/CALL/SET_FLAGS) and two passive tees
(KEY_DUP, SD_DUP) — see the write-up at
https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/pyramid/pyraos-4.03-m1.md .

This module holds only the added code (our own, assembled Thumb-2), the four splice branches, the addresses they go
to, and SHA-256 hashes. It needs your own copy of Squarp's 4.03 `PyraOs.bin`; it refuses anything that is not
byte-for-byte that build, and checks its own result. No Squarp code is distributed here.
"""

import hashlib

BASE = 0x08010000                # the image is linked here; file offset = address - BASE
BLOB_VMA = 0x0809B000            # the added code is appended at this address, in erased flash
PAD_TO = BLOB_VMA - BASE         # pad the stock image to here with 0xFF, then append the blob
STOCK_LEN = 567504               # stock ends at 0x0809A8D0
STOCK_SHA256 = "d81eb2e7be582c41dd7ede38075c4cb47e3dcc6e9ad085bba9c0273255266472"   # Squarp PyraOS 4.03
RESULT_SHA256 = "53c8a909bf0258b5ce30f434f6b2eaa9997efda81db3a3d6112b84cf5217304c"  # PyraOS 4.03-M1
RESULT_LEN = 570148

# The assembled added code (804 bytes), position-independent Thumb-2 from pyraos-4.03-m1.s (its asm source is in
# the write-up above). Its entry (the RX veneer) is at offset 0; the other three veneers follow.
BLOB = bytes.fromhex(
    "c0b201b54ff6f071c2f202010a785a2a04d05a220a7000224a708a70f02802d1"
    "01228a70b6e08a78012a0cd0022a10d0102a1fd0502a24d0522a45d0532a63d0"
    "542a7ad0a6e07d2840f0a28002228a70a0e0102806d0502804d0522802d05428"
    "00d095e088700022ca7000234b608b60cb608fe0f72800f0888000f07f024a70"
    "88e0f72817d0ca78052a08d38b684feac31300f07f0243ea02038b6007e04b68"
    "4feac31300f07f0243ea02034b60ca78521cca706ee000f0f3f84ff6f071c2f2"
    "020100228a7065e0f7285ed0ca78052a08d38b684feac31300f07f0243ea0203"
    "8b6007e04b684feac31300f07f0243ea02034b60ca78521cca70072a4ad35322"
    "8a7000224a7345e0f7283ed04a7b002a07d100f00f024fea02120a7301224a73"
    "38e00a7b00f00f0342ea03024b681a705b1c4b6000224a732ce0f72822d0ca78"
    "052a0ad30a2a11d3cb684feac31300f07f0243ea0203cb6010e04b684feac313"
    "00f07f0243ea02034b6007e08b684feac31300f07f0243ea02038b60ca78521c"
    "ca7007e0c0228a7004e000228a7001e000228a70bde80140f02840f28133c0f6"
    "070318472de90f504ff6f071c2f202018a78c02a19d100228a70d1f804c08868"
    "cb6819464cf0010ce0470346f02000f09ff87d2000f09cf8552000f099f81846"
    "00f08af8f72000f093f8bde80f502de9f04f4af6d523c0f6010318472de90f50"
    "4ff6f072c2f20202537813f0010f13d002460b46f02000f07bf87d2000f078f8"
    "212000f075f8104600f05bf8184600f058f8f72000f06cf8bde80f502de9f04f"
    "4cf2ed73c0f6020318472de90f504ff6f073c2f202035b7813f0020f17d01346"
    "1e2b00d91e23f02000f052f87d2000f04ff8412000f04cf800229a4204d2885c"
    "00f02ff8521cf8e7f72000f041f8bde80f502de9f04f4bf2c553c0f606031847"
    "2de9f0414ff6f077c2f202077e68bd68102d00d91025f02000f02af87d2000f0"
    "27f8512000f024f80024ac4204d2305d00f007f8641cf8e7f72000f019f8bde8"
    "f08110b5c4b24fea141000f011f804f00f0000f00df810bd70b504461c2524fa"
    "05f000f00f0000f003f82d1ff7d570bd2de90f5040f2fd43c0f607039847bde8"
    "0f507047"
)

# Four 4-byte splices: at each site the stock instruction(s) are replaced by `b.w` into a veneer, which runs the
# displaced instruction(s) and returns. (address, expected stock bytes, the b.w bytes we write).
SPLICES = [
    (0x0807037C, "c0b2f028", "2af040be"),   # vector_55 RX ISR (displaces uxtb r0,r0 ; cmp r0,#0xf0)
    (0x0801AAD0, "2de9f04f", "80f068bb"),   # scanner task (deferred-CALL executor; displaces the prologue)
    (0x0802C7E8, "2de9f04f", "6ef008bd"),   # panel-key dispatch (KEY_DUP tee; also the key-inject entry)
    (0x0806B5C0, "2de9f04f", "2ff043be"),   # f_write (SD_DUP tee)
]


class FirmwareError(RuntimeError):
    pass


def build_image(stock: bytes) -> bytes:
    """Return the PyraOS 4.03-M1 image for a stock 4.03 `PyraOs.bin` (bytes). Raises FirmwareError unless `stock`
    is byte-for-byte Squarp's 4.03 and the result matches the expected SHA-256."""
    if hashlib.sha256(stock).hexdigest() != STOCK_SHA256:
        raise FirmwareError("this is not stock Squarp PyraOS 4.03 (its SHA-256 differs)")
    img = bytearray(stock)
    assert len(BLOB) == 804 and len(img) == STOCK_LEN
    for addr, exp, new in SPLICES:
        off = addr - BASE
        if img[off:off + 4].hex() != exp:
            raise FirmwareError(f"unexpected bytes at {addr:#010x}")
        img[off:off + 4] = bytes.fromhex(new)
    img += b"\xff" * (PAD_TO - len(img))
    img += BLOB
    if hashlib.sha256(img).hexdigest() != RESULT_SHA256:
        raise FirmwareError("internal error: the result is not the expected PyraOS 4.03-M1 image")
    return bytes(img)


def build_file(stock_path: str, out_path: str) -> int:
    """Read a stock image, write the 4.03-M1 image, return its length."""
    with open(stock_path, "rb") as f:
        img = build_image(f.read())
    with open(out_path, "wb") as f:
        f.write(img)
    return len(img)


FLASH_HELP = """\
Flashing PyraOS 4.03-M1 (reversible):
  1. Keep your stock PyraOs.bin — it is your way back.
  2. Copy the built image onto a FAT32 SD card as `PyraOs.bin` (the updater only looks for that name).
  3. Power the Pyramid on holding the menu encoder; wait a few seconds.
  4. Confirm over MIDI: `jtx-remote --port NAME pyramid ping`.
To revert, flash your stock PyraOs.bin the same way. The SD updater runs in the boot loader (before the app),
so a dead app is always re-flashable."""
