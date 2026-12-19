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
