"""tests/test_fuzz_formats.py — the malformed-container safety net.

The hand-written parsers (mp4 box walk, mp3 frame walk, RIFF, FLAC
STREAMINFO, Ogg pages, SMF) are the engine's biggest untested surface:
one bad length field could loop, allocate, or raise out of scan. Six
containers × six malformed inputs each — truncate / zeroed length
field / huge length field / binary junk in the middle / empty / 10 MB
of random bytes — and the contract: ``extract_asset`` never raises (an
extractor failure lands in ``meta.extract.error``) and returns
``str | None``. No uncaught exception, no hang, no OOM.
"""

from __future__ import annotations

import os
import struct

import pytest

from asset_engine import db as dbmod
from asset_engine import extract as extract_mod

_RAND10 = os.urandom(10 << 20)


def _mp4() -> bytes:
    def box(btype: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", 8 + len(payload)) + btype + payload

    ftyp = box(b"ftyp", b"isom" + struct.pack(">I", 0x200) + b"isomiso2")
    mvhd = box(b"mvhd", struct.pack(">B3sIIII", 0, b"\x00\x00\x00",
                                    0, 0, 1000, 2500))
    return ftyp + box(b"moov", mvhd)


def _mp3() -> bytes:
    # MPEG1 Layer III, 128 kbps, 44.1 kHz + a body of frames' worth of junk
    return b"\xff\xfb\x90\x00" + os.urandom(4096)


def _wav() -> bytes:
    fmt = struct.pack("<HHIIHH", 1, 2, 44100, 176400, 4, 16)
    audio = os.urandom(8192)
    return (b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt) + 8 + len(audio))
            + b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
            + b"data" + struct.pack("<I", len(audio)) + audio)


def _flac() -> bytes:
    si = bytearray(34)
    si[0:2] = (4096).to_bytes(2, "big")
    si[2:4] = (4096).to_bytes(2, "big")
    si[10] = (44100 >> 12) & 0xFF
    si[11] = (44100 >> 4) & 0xFF
    si[12] = ((44100 & 0xF) << 4) | (1 << 1) | ((16 - 1) >> 4)
    si[13] = ((16 - 1) & 0xF) << 4 | ((88200 >> 32) & 0xF)
    si[14:18] = (88200 & 0xFFFFFFFF).to_bytes(4, "big")
    return b"fLaC" + bytes([0x00, 0x00, 0x00, 0x22]) + bytes(si)


def _ogg() -> bytes:
    def page(seq: int, granule: int, payload: bytes, ht: int = 0) -> bytes:
        nsegs = max(1, (len(payload) + 254) // 255)
        segs = [min(255, len(payload) - 255 * i) for i in range(nsegs)]
        return (b"OggS" + bytes([0, ht])
                + granule.to_bytes(8, "little", signed=True)
                + (1).to_bytes(4, "little") + seq.to_bytes(4, "little")
                + (0).to_bytes(4, "little")
                + bytes([nsegs]) + bytes(segs) + payload)

    ident = (b"\x01vorbis" + (0).to_bytes(4, "little") + bytes([2])
             + (44100).to_bytes(4, "little") + bytes(14))
    return page(0, 0, ident) + page(1, 88200, b"\x01" + bytes(20), ht=4)


def _mid() -> bytes:
    track = (b"\x00\xFF\x03\x04Piano" + b"\x00\xFF\x51\x03"
             + struct.pack(">I", 500_000)[1:] + b"\x00\xFF\x2F\x00")
    return (b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480)
            + b"MTrk" + struct.pack(">I", len(track)) + track)


def _sub(b: bytes, off: int, val: bytes) -> bytes:
    return b[:off] + val + b[off + len(val):]


CONTAINERS: dict[str, tuple[bytes, list[tuple[str, object]]]] = {
    ".mp4": (_mp4(), [
        ("len0", lambda b: _sub(b, 56, b"\x00\x00\x00\x00")),
        ("len_huge", lambda b: _sub(b, 56, b"\xff\xff\xff\xff")),
    ]),
    ".mp3": (_mp3(), [
        # bitrate index 15 is reserved — an unknown table entry
        ("len_huge", lambda b: _sub(b, 2, b"\xef")),
    ]),
    ".wav": (_wav(), [
        ("len0", lambda b: _sub(b, 40, b"\x00\x00\x00\x00")),
        ("len_huge", lambda b: _sub(b, 40, b"\xff\xff\xff\xff")),
    ]),
    ".flac": (_flac(), [
        ("len0", lambda b: _sub(b, 1, b"\x00\x00\x00")),
        ("len_huge", lambda b: _sub(b, 1, b"\xff\xff\xff")),
    ]),
    ".ogg": (_ogg(), [
        ("len0", lambda b: _sub(b, 6, b"\x00" * 8)),
        ("len_huge", lambda b: _sub(b, 6, b"\xff" * 8)),
    ]),
    ".mid": (_mid(), [
        ("len0", lambda b: _sub(b, 18, b"\x00\x00\x00\x00")),
        ("len_huge", lambda b: _sub(b, 18, b"\xff\xff\xff\xff")),
    ]),
}

COMMON = [
    ("truncate", lambda b: b[: max(1, len(b) // 2)]),
    ("junk", lambda b: b[: min(8, len(b))] + os.urandom(2048) + b[-8:]),
    ("empty", lambda b: b""),
    ("random10mb", lambda b: _RAND10),
]


@pytest.fixture
def fuzz_db(tmp_path):
    conn = dbmod.init_db(tmp_path / "fuzz.db")
    aid = conn.execute(
        "INSERT INTO assets(sha256, bytes, ext, first_seen, last_seen) "
        "VALUES('f' * 64, 10, '.bin', 't', 't')").lastrowid
    conn.commit()
    return conn, aid, tmp_path


@pytest.mark.parametrize("ext", sorted(CONTAINERS))
def test_fuzz_containers(ext, fuzz_db, tmp_path):
    conn, aid, tmp = fuzz_db
    base, specials = CONTAINERS[ext]
    cases = [(label, fn(base)) for label, fn in specials + COMMON]
    for label, data in cases:
        p = tmp / f"fuzz{ext}"
        p.write_bytes(data)
        body = extract_mod.extract_asset(conn, aid, str(p), ext=ext)
        assert body is None or isinstance(body, str), (ext, label)
    conn.commit()