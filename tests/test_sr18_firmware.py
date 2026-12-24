"""sr18_firmware: the V2.07 build from the stock 1.02 update (the full build runs only where Alesis' own file is
given, SR18_STOCK_SYX=path: it is not ours to ship)."""
import hashlib
import os
import pathlib

import pytest

from jtxremote.devices import sr18_download as D
from jtxremote.devices import sr18_firmware as F


def test_edits_are_well_formed():
    sites = [(at, len(bytes.fromhex(new))) for _, at, old, new in F.EDITS]
    assert [n for _, n in sites] == [4, 2, 512, 5]
    assert all(len(old) == 64 for _, _, old, _ in F.EDITS)
    ends = sorted((at, at + n) for at, n in sites)
    assert all(a[1] <= b[0] for a, b in zip(ends, ends[1:]))      # no overlaps


def test_decode_encode_round_trip():
    msg = D._encode_block(0x20000, bytes(range(192)))
    assert F._encode(F._decode(msg), len(msg)) == msg


def test_refuses_a_file_that_is_not_stock():
    with pytest.raises(ValueError, match="not the stock"):
        F.build_v207(D._encode_block(0x20000, bytes(192)))


@pytest.mark.skipif(not os.environ.get("SR18_STOCK_SYX"), reason="needs Alesis' ld32-app-1.02.syx (SR18_STOCK_SYX)")
def test_builds_the_documented_v207():
    out = F.build_v207(pathlib.Path(os.environ["SR18_STOCK_SYX"]).read_bytes())
    assert hashlib.sha256(out).hexdigest() == F.V207_SHA256


# ---- apply_edits on a synthetic update file (no Alesis bytes) ----------------------------------------------------
def _synthetic_update(nblocks=4):
    image = bytes((i * 37 + 11) & 0xFF for i in range(nblocks * D.BLOCK))
    syx = b"".join(D._encode_block(0x20000 + k * D.BLOCK, image[k * D.BLOCK:(k + 1) * D.BLOCK])
                   for k in range(nblocks))
    return image, syx


def _image_of(syx):
    return b"".join(F.decode_message(m)[:-F.TRAILER] for m in D.split_messages(syx))


def test_apply_edits_patches_across_a_block_boundary_and_keeps_the_rest():
    image, syx = _synthetic_update()
    at, new = D.BLOCK - 3, bytes.fromhex("a1b2c3d4e5f6")                  # 3 bytes in block 0, 3 in block 1
    old_sha = hashlib.sha256(image[at:at + len(new)]).hexdigest()
    out = F.apply_edits(syx, [("test edit", at, old_sha, new.hex()), ("unchecked", 500, None, "ff")])
    want = bytearray(image)
    want[at:at + len(new)] = new
    want[500] = 0xFF
    assert _image_of(out) == bytes(want)
    before, after = D.split_messages(syx), D.split_messages(out)
    assert [len(m) for m in after] == [len(m) for m in before]
    assert after[3] == before[3] and after[0] != before[0]                # an untouched block is kept byte for byte
    for m in after:                                                       # every block's XOR is right
        raw = F.decode_message(m)
        assert raw[-1] == F.block_xor(raw)
        assert D.decode_block_data(m)[0] == D.decode_block_data(before[after.index(m)])[0]   # address unchanged


def test_apply_edits_refuses_wrong_stock_bytes_and_overruns():
    image, syx = _synthetic_update()
    with pytest.raises(ValueError, match="not the expected ones"):
        F.apply_edits(syx, [("e", 10, "00" * 32, "01")])
    with pytest.raises(ValueError, match="past the end"):
        F.apply_edits(syx, [("e", len(image) - 1, None, "0102")])


def test_apply_edits_with_no_edits_is_the_identity():
    _, syx = _synthetic_update()
    assert F.apply_edits(syx, []) == syx


# ---- pacing an update: the erase wait after each block that starts a 128 KB sector -------------------------------
APP_LEN = 327_632                                        # V2.07's decoded app: 1706 blocks of 192 bytes + one of 80


def v207_shaped_update(n=APP_LEN, seed=5):
    """An update file with V2.07's message layout (192-byte blocks from 0x20000, a short last one) over synthetic
    bytes (no Alesis bytes): (image, syx)."""
    image = b"".join(hashlib.sha256(bytes([seed]) + k.to_bytes(4, "little")).digest()
                     for k in range(-(-n // 32)))[:n]
    out = bytearray()
    for o in range(0, n, D.BLOCK):
        data = image[o:o + D.BLOCK]
        if len(data) == D.BLOCK:
            out += D._encode_block(F.APP_AT + o, data)
        else:
            raw = bytearray(data) + (F.APP_AT + o).to_bytes(4, "little") + bytes(5) + b"\x05"
            raw.append(F.block_xor(raw + b"\x00"))
            out += F.encode_message(bytes(raw), 1 + len(D.HEADER) + -(-len(raw) * 8 // 7) + 1)
    return image, bytes(out)


def test_the_v207_layout_has_three_sector_start_messages():
    image, syx = v207_shaped_update()
    msgs = D.split_messages(syx)
    assert len(msgs) == 1707 and len(msgs[-1]) == 111
    lay = F.block_layout(msgs)
    assert lay[0] == (0x20000, 192) and lay[682] == (0x3FF80, 192) and lay[1365] == (0x5FFC0, 192)
    assert lay[-1] == (0x6FF80, 80)
    assert F.sector_start_messages(msgs) == [0, 682, 1365]
    assert F.update_image(syx) == image


def test_sector_starts_come_from_the_load_address_and_length_not_the_index():
    # a block whose 32-byte pages miss the boundary does not count; one that reaches it from below does
    near = D._encode_block(0x40000 - 0xC0 + 0x10, bytes(192))     # pages at ...F50 + 32k: none on 0x40000
    reach = D._encode_block(0x40000 - 0xA0, bytes(192))           # page 5 is at 0x40000
    exact = D._encode_block(0x480000, bytes(192))
    assert F.sector_start_messages([near, reach, exact]) == [1, 2]


def test_update_gaps_wait_after_each_sector_start_only():
    _, syx = v207_shaped_update()
    msgs = D.split_messages(syx)
    g = F.update_gaps(msgs)
    assert [k for k, x in enumerate(g) if x == D.ERASE_WAIT] == [0, 682, 1365] and D.ERASE_WAIT == 4.0
    assert all(x == D.message_gap(len(m)) for k, (x, m) in enumerate(zip(g, msgs)) if k not in (0, 682, 1365))


def test_stream_update_sleeps_the_erase_wait_after_sector_starts(monkeypatch):
    _, syx = v207_shaped_update()
    import time
    slept, sent = [], []
    monkeypatch.setattr(time, "sleep", slept.append)

    class Port:
        send = sent.append
    assert F.stream_update(Port(), syx) == 1707
    assert sent == D.split_messages(syx) and slept == F.update_gaps(sent)
    assert slept[0] == slept[682] == slept[1365] == 4.0 and slept[1] < 0.2


def test_update_image_refuses_a_file_that_is_not_one_contiguous_app():
    _, syx = _synthetic_update()
    msgs = D.split_messages(syx)
    with pytest.raises(ValueError, match="not one contiguous"):
        F.update_image(msgs[0] + msgs[2])
    with pytest.raises(ValueError, match="not one contiguous"):
        F.update_image(D._encode_block(0x480000, bytes(192)))
