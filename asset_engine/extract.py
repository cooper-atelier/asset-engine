"""Per-asset metadata extraction.

Dispatch is table-driven off ``formats.FORMATS`` (appendix B): a Format's
``extractor`` names a PURE function here (registered in ``EXTRACTORS``) that
reads the file and returns any of width/height/duration_ms/mime/format/
text_body; ``text=True`` formats additionally get their body read (tag
stripped when ``markup=True``) and indexed into ``texts.body``. Extractors
cover rasters (Pillow dims), mp4-family boxes, mp3 frame walk, wav RIFF,
flac STREAMINFO, ogg page walk, SMF (midi duration + text events), svg
root-element dims, and ipynb cells.

Results land in assets columns, ``assets.meta['extract']``, and ``texts``.
The caller upserts the FTS row, which reads the body back from ``texts``
(and appends camelCase/snake_case identifier splits for code files —
search.split_identifiers).
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import sqlite3

from . import formats
from .db import now_iso

# derived sets (single source: formats.FORMATS)
TEXT_EXTS = formats.ext_set(lambda f: f.text)
MARKUP_EXTS = formats.ext_set(lambda f: f.markup)
CODE_EXTS = formats.ext_set(lambda f: f.kind == "code")
MAX_TEXT_BYTES = 1_000_000

# MPEG audio tables (kbps by (version, layer), index 1..14; 0 = invalid)
_MPEG_BITRATES = {
    (1, 1): (32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (1, 2): (32, 48, 56, 64, 96, 112, 128, 160, 192, 224, 256, 320, 384, 0),
    (1, 3): (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (2, 1): (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 0),
    (2, 3): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 0),
    (2.5, 1): (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2.5, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 0),
    (2.5, 3): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 0),
}
_MPEG_SPS = {  # samples per frame
    (1, 1): 384, (1, 2): 1152, (1, 3): 1152,
    (2, 1): 384, (2, 2): 1152, (2, 3): 576,
    (2.5, 1): 384, (2.5, 2): 1152, (2.5, 3): 576,
}
_MPEG_SRATES = {1: (44100, 48000, 32000), 2: (22050, 24000, 16000),
                2.5: (11025, 12000, 8000)}

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t]+")


def mp4_duration_ms(path: str) -> int | None:
    """Top-level box walk -> moov -> mvhd; version 0 (32-bit) and 1 (64-bit)."""
    try:
        fsize = os.path.getsize(path)
        with open(path, "rb") as f:
            def iter_boxes(start: int, end: int):
                pos = start
                while pos + 8 <= end:
                    f.seek(pos)
                    hdr = f.read(8)
                    if len(hdr) < 8:
                        return
                    size = int.from_bytes(hdr[:4], "big")
                    btype = hdr[4:8]
                    if size == 1:
                        ext = f.read(8)
                        if len(ext) < 8:
                            return
                        size = int.from_bytes(ext, "big")
                    elif size == 0:
                        size = end - pos
                    if size < 8:
                        return
                    yield btype, pos, size
                    pos += size

            moov = None
            for btype, pos, size in iter_boxes(0, fsize):
                if btype == b"moov":
                    moov = (pos + 8, pos + size)
                    break
            if moov is None:
                return None
            for btype, pos, size in iter_boxes(moov[0], moov[1]):
                if btype != b"mvhd":
                    continue
                f.seek(pos + 8)
                head = f.read(32)
                if len(head) < 20:
                    return None
                version = head[0]
                if version == 1:
                    if len(head) < 32:
                        return None
                    timescale = int.from_bytes(head[20:24], "big")
                    duration = int.from_bytes(head[24:32], "big")
                else:
                    timescale = int.from_bytes(head[12:16], "big")
                    duration = int.from_bytes(head[16:20], "big")
                if timescale:
                    return duration * 1000 // timescale
                return None
            return None
    except OSError:
        return None


def mp3_duration_ms(path: str) -> int | None:
    """Frame-header walk after ID3v2 skip. Counts every frame, so VBR files
    are exact (duration = frames * samples_per_frame / sample_rate); no
    Xing/VBRI needed. P2-13."""
    try:
        with open(path, "rb") as f:
            head = f.read(10)
            if len(head) < 10:
                return None
            if head[:3] == b"ID3":
                sz = ((head[6] & 0x7F) << 21) | ((head[7] & 0x7F) << 14) | \
                     ((head[8] & 0x7F) << 7) | (head[9] & 0x7F)
                f.seek(10 + sz)
            else:
                f.seek(0)  # the 10-byte peek must not eat the first frame
            total_samples = 0
            sr = None
            guard = 0
            while True:
                h = f.read(4)
                if len(h) < 4:
                    break
                if h[0] != 0xFF or (h[1] & 0xE0) != 0xE0:
                    break
                ver_bits = (h[1] >> 3) & 0x03
                layer_bits = (h[1] >> 1) & 0x03
                br_idx = (h[2] >> 4) & 0x0F
                sr_idx = (h[2] >> 2) & 0x03
                pad = (h[2] >> 1) & 0x01
                ver = {3: 1, 2: 2, 0: 2.5}.get(ver_bits)
                layer = {1: 3, 2: 2, 3: 1}.get(layer_bits)
                if ver is None or layer is None or sr_idx == 3 or br_idx in (0, 15):
                    break
                sr = _MPEG_SRATES[ver][sr_idx]
                kbps = _MPEG_BITRATES[(ver, layer)][br_idx - 1]
                if kbps == 0:
                    break
                sps = _MPEG_SPS[(ver, layer)]
                if layer == 1:  # slot formula: (12*bitrate/sr + pad) * 4
                    frame = (int(12 * kbps * 1000 / sr) + pad) * 4
                else:
                    frame = int(sps * kbps * 1000 / 8 / sr) + pad
                if frame <= 4:
                    break
                total_samples += sps
                f.seek(frame - 4, os.SEEK_CUR)
                guard += 1
                if guard > 3_000_000:
                    break
            if not total_samples or not sr:
                return None
            return int(total_samples * 1000 / sr)
    except OSError:
        return None


def wav_duration_ms(path: str) -> int | None:
    """RIFF walk: fmt 'nAvgBytesPerSec' + data chunk size. P2-13."""
    try:
        with open(path, "rb") as f:
            hdr = f.read(12)
            if len(hdr) < 12 or hdr[:4] != b"RIFF" or hdr[8:12] != b"WAVE":
                return None
            byte_rate = None
            data_size = None
            while True:
                ch = f.read(8)
                if len(ch) < 8:
                    break
                ctype = ch[:4]
                csz = int.from_bytes(ch[4:8], "little")
                if ctype == b"fmt ":
                    fmt = f.read(min(csz, 64))
                    if len(fmt) >= 12:
                        byte_rate = int.from_bytes(fmt[8:12], "little")
                    if csz > len(fmt):
                        f.seek(csz - len(fmt), os.SEEK_CUR)
                elif ctype == b"data":
                    data_size = csz
                    break
                else:
                    f.seek(csz + (csz & 1), os.SEEK_CUR)  # pad to even
            if byte_rate and data_size:
                return int(data_size * 1000 / byte_rate)
            return None
    except OSError:
        return None


def flac_duration_ms(path: str) -> int | None:
    """STREAMINFO total-samples field (A-7). R6-2: the sample rate is **20
    bits** — ``si[10:13] >> 4``; the old ``si[10:14] >> 4`` grabbed 28 bits
    (rate + channels + bps) and turned a real 2 s file into 7 ms. The old
    ``(max_block-1)*min_block`` fallback was dimensionally wrong and
    STREAMINFO alone cannot derive duration without frame headers — dropped
    (encoders that stream-encode leave total_samples 0 → None)."""
    try:
        with open(path, "rb") as f:
            if f.read(4) != b"fLaC":
                return None
            hdr = f.read(4)
            if len(hdr) < 4 or not (hdr[0] & 0x7F) == 0:
                return None  # first block must be STREAMINFO
            blen = int.from_bytes(hdr[1:4], "big")
            si = f.read(min(blen, 34))
            if len(si) < 18:
                return None
            total_samples = int.from_bytes(si[10:18], "big") & 0xFFFFFFFFF
            if not total_samples:
                return None
            sr = int.from_bytes(si[10:13], "big") >> 4
            return total_samples * 1000 // sr if sr else None
    except OSError:
        return None


def _ogg_page_end(buf: bytes, off: int) -> int | None:
    """End offset of the OggS page starting at ``off`` (within buf), else None."""
    if off + 27 > len(buf):
        return None
    nsegs = buf[off + 26]
    seg_end = off + 27 + nsegs
    if seg_end > len(buf):
        return None
    return seg_end + sum(buf[off + 27:seg_end])


def ogg_duration_ms(path: str) -> int | None:
    """Identification header (vorbis sample rate, or OpusHead pre-skip on the
    48 kHz grid) + the last page's granule position. R6-6: reads a head
    window and a tail window only — the old whole-file read blew up on
    hundred-MB audio. Opus duration = (last_granule - pre_skip) / 48000."""
    try:
        with open(path, "rb") as f:
            head = f.read(65536)
            f.seek(0, os.SEEK_END)
            size = f.tell()
            tail_off = max(0, size - 262144)
            f.seek(tail_off)
            tail = f.read()
    except OSError:
        return None
    if head[:4] != b"OggS":
        return None
    samplerate = None
    preskip = None
    pos = 0
    while pos + 27 <= len(head):  # identification headers live in page 0/1
        if head[pos:pos + 4] != b"OggS":
            break
        granule = int.from_bytes(head[pos + 6:pos + 14], "little", signed=True)
        dend = _ogg_page_end(head, pos)
        if dend is None or dend > len(head):
            break
        payload = head[pos + 27 + head[pos + 26]:dend]
        if (samplerate is None and granule == 0 and len(payload) >= 30
                and payload[:7] == b"\x01vorbis"):  # vorbis id header is
            # exactly 30 bytes — the old > 30 rejected real ffmpeg files
            samplerate = int.from_bytes(payload[12:16], "little")
        if preskip is None and len(payload) >= 12 and payload[:8] == b"OpusHead":
            preskip = int.from_bytes(payload[10:12], "little")
        if dend <= pos:
            break
        pos = dend
    if samplerate is None and preskip is None:
        return None  # no rate -> granules are unconvertible
    # last page: the last OggS in the tail whose page ends exactly at EOF
    # (audio data can contain stray "OggS" bytes — the end-match rejects them)
    last_granule = None
    i = tail.rfind(b"OggS")
    while i >= 0:
        dend = _ogg_page_end(tail, i)
        if dend is not None and dend == size - tail_off:
            granule = int.from_bytes(tail[i + 6:i + 14], "little", signed=True)
            if granule >= 0:
                last_granule = granule
            break
        i = tail.rfind(b"OggS", 0, i)
    if last_granule is None:
        return None
    if samplerate:
        return last_granule * 1000 // samplerate
    return max(0, last_granule - preskip) * 1000 // 48000  # opus: 48 kHz grid


def midi_smf(path: str) -> dict:
    """Standard MIDI File walk (A-6): FF 01/02/03/05 text events -> text_body;
    max end-of-track tick + tempo-map accumulation -> duration_ms (R6-7)."""
    out: dict = {}
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return out
    if len(data) < 14 or data[:4] != b"MThd":
        return out
    ntrks = int.from_bytes(data[10:12], "big")
    division = int.from_bytes(data[12:14], "big")
    if division & 0x8000:
        division = 0  # SMPTE timecode — unsupported
    texts: list[str] = []
    tempo_events: list[tuple[int, int]] = []  # (tick, tempo µs/quarter) — R6-7
    max_tick = 0
    pos = 14
    for _ in range(ntrks):
        if data[pos:pos + 4] != b"MTrk" or pos + 8 > len(data):
            break
        tlen = int.from_bytes(data[pos + 4:pos + 8], "big")
        end = min(pos + 8 + tlen, len(data))
        pos += 8
        cur = 0
        status = 0
        try:
            while pos < end:
                d = 0
                while True:
                    b = data[pos]
                    pos += 1
                    d = (d << 7) | (b & 0x7F)
                    if not b & 0x80:
                        break
                cur += d
                ev = data[pos]
                pos += 1
                if ev == 0xFF:  # meta event
                    mtype = data[pos]
                    pos += 1
                    ln = 0
                    while True:
                        b = data[pos]
                        pos += 1
                        ln = (ln << 7) | (b & 0x7F)
                        if not b & 0x80:
                            break
                    payload = data[pos:pos + ln]
                    pos += ln
                    if mtype in (0x01, 0x02, 0x03, 0x05) and ln:
                        s = payload.decode("utf-8", "ignore").strip("\x00 \t\r\n")
                        if s:
                            texts.append(s)
                    elif mtype == 0x51 and ln >= 3:
                        tempo_events.append((cur, int.from_bytes(payload[:3], "big")))
                    elif mtype == 0x2F:
                        max_tick = max(max_tick, cur)
                elif ev in (0xF0, 0xF7):  # sysex
                    ln = 0
                    while True:
                        b = data[pos]
                        pos += 1
                        ln = (ln << 7) | (b & 0x7F)
                        if not b & 0x80:
                            break
                    pos += ln
                else:
                    if ev >= 0x80:
                        status = ev
                    typ = status & 0xF0
                    n = {0xC0: 1, 0xD0: 1}.get(typ, 2)
                    pos += n
        except IndexError:
            break  # truncated track — keep what we have
        pos = end
    if division and max_tick:
        # R6-7: accumulate Δticks × tempo between tempo changes (the old
        # "last tempo × all ticks" drifted on pieces with tempo maps:
        # 480 ticks @500000 + 480 @250000 @480dpi read 500 ms instead of 750).
        tempo_events.sort()
        acc_ms = 0.0
        prev_t, prev_T = 0, 500_000  # SMF default tempo
        for t, T in tempo_events:
            if t >= max_tick:
                break
            acc_ms += (t - prev_t) * prev_T / (division * 1000)
            prev_t, prev_T = t, T
        if max_tick > prev_t:
            acc_ms += (max_tick - prev_t) * prev_T / (division * 1000)
        out["duration_ms"] = int(acc_ms)
    if texts:
        out["text_body"] = "\n".join(texts)
    return out


_SVG_ROOT_RE = re.compile(r"<svg\b[^>]*>", re.I)
# R6-1: both quotes (single + double) and an optional ``px`` suffix, with the
# closing quote REQUIRED — the old ``(?![%a-z])`` lookahead backtracked a digit
# instead of failing, so ``width="100%"`` yielded 10 and ``width="240px"``
# yielded 24. Now ``%``/``pt``/``em``/… simply don't match → viewBox fallback.
_SVG_ATTR_RE = lambda attr: re.compile(  # noqa: E731
    attr + r"""\s*=\s*["']\s*([\d.]+)\s*(?:px)?\s*["']""", re.I)
_SVG_VIEWBOX_RE = re.compile(
    r"""viewBox\s*=\s*["'][-\d.,\s]+?([\d.]+)[,\s]+([\d.]+)["']""", re.I)


def svg_dims(path: str) -> dict:
    """Root-element width/height, else viewBox (A-1: SVGs had no dims)."""
    out: dict = {}
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            head = f.read(8192)
    except OSError:
        return out
    m = _SVG_ROOT_RE.search(head)
    if not m:
        return out
    tag = m.group(0)

    def num(attr: str):
        mm = _SVG_ATTR_RE(attr).search(tag)
        return float(mm.group(1)) if mm else None

    w, h = num("width"), num("height")
    if w is None or h is None:
        mm = _SVG_VIEWBOX_RE.search(tag)
        if mm:
            w = w if w is not None else float(mm.group(1))
            h = h if h is not None else float(mm.group(2))
    if w and w > 0:
        out["width"] = int(round(w))
    if h and h > 0:
        out["height"] = int(round(h))
    return out


def ipynb_cells(path: str) -> dict:
    """Notebook JSON -> cells[].source joined (A-2). v4 ``cells[]`` or v3
    ``worksheets[].cells[]`` (R6-4)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            nb = json.load(f)
    except (OSError, ValueError):
        return {}
    parts = []
    cells = nb.get("cells") or [
        c for ws in (nb.get("worksheets") or []) for c in (ws.get("cells") or [])
    ]
    for cell in cells:
        src = cell.get("source") or []
        parts.append("".join(src) if isinstance(src, list) else str(src))
    body = "\n".join(parts).strip()
    return {"text_body": body} if body else {}


def _extract_pillow_image(path: str) -> dict:
    out: dict = {}
    try:
        from PIL import Image

        with Image.open(path) as im:
            out["width"] = int(im.width)
            out["height"] = int(im.height)
            fmt = (im.format or "").lower()
            if fmt:
                out["format"] = fmt
                guess = mimetypes.guess_type(
                    "x." + ("jpeg" if fmt == "jpg" else fmt))[0]
                if guess:
                    out["mime"] = guess
    except Exception:
        pass
    return out


formats.register_extractor("pillow_image", _extract_pillow_image)
formats.register_extractor("mp4_boxes", lambda p: _opt("duration_ms", mp4_duration_ms(p)))
formats.register_extractor("mp3_frames", lambda p: _opt("duration_ms", mp3_duration_ms(p)))
formats.register_extractor("wav_riff", lambda p: _opt("duration_ms", wav_duration_ms(p)))
formats.register_extractor("flac_streaminfo", lambda p: _opt("duration_ms", flac_duration_ms(p)))
formats.register_extractor("ogg_pages", lambda p: _opt("duration_ms", ogg_duration_ms(p)))
formats.register_extractor("midi_smf", midi_smf)
formats.register_extractor("svg_dims", svg_dims)
formats.register_extractor("ipynb_cells", ipynb_cells)


def _opt(key: str, value):
    return {key: value} if value is not None else {}


def write_body(conn: sqlite3.Connection, asset_id: int, body: str) -> int:
    """Write/overwrite ``texts.body`` for an asset (the SLM backfill path:
    external PDF→MD/OCR products come back via ``ae annotate --text-file``
    and land in FTS like any extracted text). Returns the char count."""
    conn.execute(
        """INSERT INTO texts(asset_id, kind, chars, truncated, extracted_at, body)
           VALUES(?,?,?,?,?,?)
           ON CONFLICT(asset_id) DO UPDATE SET body=excluded.body,
             chars=excluded.chars, extracted_at=excluded.extracted_at""",
        (asset_id, "backfill", len(body), 0, now_iso(), body),
    )
    return len(body)


def _read_text_body(abspath: str, ext: str):
    """(body, chars, truncated) or (None, 0, 0) on unreadable."""
    try:
        with open(abspath, encoding="utf-8", errors="replace") as f:
            raw = f.read(MAX_TEXT_BYTES + 1)
    except OSError:
        return None, 0, 0
    truncated = len(raw) > MAX_TEXT_BYTES
    body = raw[:MAX_TEXT_BYTES]
    if ext in MARKUP_EXTS:
        body = _WS_RE.sub(" ", _TAG_RE.sub(" ", body))
    return body, len(body), 1 if truncated else 0


def extract_asset(conn: sqlite3.Connection, asset_id: int, abspath: str,
                  ext: str | None = None) -> str | None:
    """Table-driven extraction off ``formats.FORMATS``. Returns the text body
    (or None) for the caller to hand to ``search.upsert_fts_row``."""
    if ext is None:
        ext = os.path.splitext(abspath)[1].lower()
    fmt = formats.get(ext)
    updates: dict[str, object] = {}
    extract_meta: dict = {}
    text_body: str | None = None

    res: dict = {}
    ran_ok = False
    if fmt and fmt.extractor:
        fn = formats.EXTRACTORS.get(fmt.extractor)
        if fn:
            try:
                res = fn(abspath) or {}
                ran_ok = True
            except Exception as e:
                # R6-3: surface extractor failures (the old bare except
                # swallowed them silently — formats.d/README.md claimed
                # `unreadable` counting). A file that parses but fails
                # extraction is not unreadable: it lands in meta.extract.error.
                extract_meta["error"] = f"{type(e).__name__}: {e}"
                res = {}
    for col in ("width", "height", "duration_ms"):
        if res.get(col) is not None:
            updates[col] = res[col]
    if res.get("format"):
        extract_meta["format"] = res["format"]
    if res.get("mime"):
        updates["mime"] = res["mime"]
    if "mime" not in updates:
        if ext in formats.MIME_OVERRIDES:  # A-8: .ts -> text/plain, not video/mp2t
            updates["mime"] = formats.MIME_OVERRIDES[ext]
        elif fmt and fmt.mime:
            updates["mime"] = fmt.mime
        else:
            guess = mimetypes.guess_type(abspath)[0]
            if guess:
                updates["mime"] = guess

    body: str | None = None
    chars = truncated = 0
    if res.get("text_body") is not None:
        raw_body = str(res["text_body"])
        body = raw_body[:MAX_TEXT_BYTES]
        chars = len(body)
        truncated = 1 if len(raw_body) > MAX_TEXT_BYTES else 0
    elif fmt and fmt.text:
        body, chars, truncated = _read_text_body(abspath, ext)
    if body is not None:
        text_body = body
        conn.execute(
            """INSERT INTO texts(asset_id, kind, chars, truncated, extracted_at, body)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(asset_id) DO UPDATE SET kind=excluded.kind,
                 chars=excluded.chars, truncated=excluded.truncated,
                 extracted_at=excluded.extracted_at, body=excluded.body""",
            (asset_id, ext.lstrip(".") or "text", chars, truncated, now_iso(), body),
        )
        extract_meta["text_chars"] = chars
        if truncated:
            extract_meta["text_truncated"] = True

    if updates or extract_meta or ran_ok:
        row = conn.execute("SELECT meta FROM assets WHERE asset_id=?", (asset_id,)).fetchone()
        try:
            meta = json.loads(row["meta"]) if row and row["meta"] else {}
        except (ValueError, TypeError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        if extract_meta:
            meta.setdefault("extract", {}).update(extract_meta)
        ex = meta.get("extract")
        if ran_ok and isinstance(ex, dict) and "error" in ex:
            # R6-3: a clean re-run (e.g. --reextract after fixing a drop-in)
            # clears the stale error marker — keyed off ran_ok, not the else
            # branch, because this run may also write fresh extract keys
            ex.pop("error")
            if not ex:
                meta.pop("extract", None)
        sets, params = [], []
        for col in ("width", "height", "duration_ms", "mime"):
            if col in updates:
                sets.append(f"{col}=?")
                params.append(updates[col])
        sets.append("meta=?")
        params.append(json.dumps(meta, ensure_ascii=False))
        params.append(asset_id)
        conn.execute(f"UPDATE assets SET {', '.join(sets)} WHERE asset_id=?", params)
    return text_body