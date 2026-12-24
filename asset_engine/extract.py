"""Per-asset metadata extraction.

- images (.png .jpg .jpeg .gif .webp) -> Pillow width/height (+format->mime)
- .mp4/.mov/.m4a -> stdlib box walk: moov -> mvhd duration (no av dep)
- .mp3 -> stdlib frame-header walk (ID3v2 skip; exact frame count, VBR-safe)
- .wav -> RIFF fmt/data chunk parse
- text (.md .txt .tex .csv .log .json .yaml .yml + code: .py .ts .js …)
  -> texts row incl. ``body`` (source of truth for FTS/LIKE; truncate 1 MB)
- .svg/.html -> tag-stripped body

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

from .db import now_iso

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".m4a", ".m4b"}
AUDIO_EXTS = {".mp3", ".wav", ".flac", ".ogg", ".opus"}
# P2-12: code files are text — their bodies are indexed (with identifier
# splits) so `timeline` finds `getTimeline()`.
CODE_EXTS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".css", ".scss",
    ".sass", ".html", ".htm", ".rs", ".go", ".c", ".h", ".cpp", ".cc",
    ".hpp", ".java", ".rb", ".php", ".sql", ".sh", ".bash", ".zsh",
    ".toml", ".ini", ".cfg", ".conf", ".xml", ".vue", ".svelte", ".swift",
    ".kt", ".lua", ".r", ".jl", ".dart", ".pl",
}
TEXT_EXTS = {".md", ".txt", ".tex", ".csv", ".log", ".json", ".yaml", ".yml"} | CODE_EXTS
MARKUP_EXTS = {".svg", ".html", ".htm"}
MAX_TEXT_BYTES = 1_000_000

# MPEG audio tables (kbps by (version, layer), index 1..14; 0 = invalid)
_MPEG_BITRATES = {
    (1, 1): (32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (1, 2): (32, 48, 56, 64, 80, 112, 128, 160, 192, 224, 256, 320, 384, 0),
    (1, 3): (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (2, 1): (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (2, 3): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (2.5, 1): (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2.5, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (2.5, 3): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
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


def write_body(conn: sqlite3.Connection, asset_id: int, body: str) -> int:
    """Write/overwrite ``texts.body`` for an asset (the SLM backfill path:
    external PDF→MD/OCR products come back via ``ae annotate --text-file``
    and land in FTS like any extracted text). Returns the char count."""
    row = conn.execute("SELECT ext FROM assets WHERE asset_id=?", (asset_id,)).fetchone()
    kind = ((row["ext"] if row else "") or "").lstrip(".") or "text"
    conn.execute(
        """INSERT INTO texts(asset_id, kind, chars, truncated, extracted_at, body)
           VALUES(?,?,?,?,?,?)
           ON CONFLICT(asset_id) DO UPDATE SET body=excluded.body,
             chars=excluded.chars, extracted_at=excluded.extracted_at""",
        (asset_id, kind, len(body), 0, now_iso(), body),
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
    """Extract dims/duration/text. Returns the text body (or None) for the
    caller to hand to ``search.upsert_fts_row``."""
    if ext is None:
        ext = os.path.splitext(abspath)[1].lower()
    updates: dict[str, object] = {}
    extract_meta: dict = {}
    text_body: str | None = None

    if ext in IMAGE_EXTS:
        try:
            from PIL import Image

            with Image.open(abspath) as im:
                updates["width"] = int(im.width)
                updates["height"] = int(im.height)
                fmt = (im.format or "").lower()
                if fmt:
                    extract_meta["format"] = fmt
                    guess = mimetypes.guess_type("x." + ("jpeg" if fmt == "jpg" else fmt))[0]
                    if guess:
                        updates["mime"] = guess
        except Exception:
            pass
    elif ext in VIDEO_EXTS:
        dur = mp4_duration_ms(abspath)
        if dur is not None:
            updates["duration_ms"] = dur
    elif ext == ".mp3":
        dur = mp3_duration_ms(abspath)
        if dur is not None:
            updates["duration_ms"] = dur
    elif ext == ".wav":
        dur = wav_duration_ms(abspath)
        if dur is not None:
            updates["duration_ms"] = dur
    if "mime" not in updates:
        guess = mimetypes.guess_type(abspath)[0]
        if guess:
            updates["mime"] = guess

    if ext in TEXT_EXTS or ext in MARKUP_EXTS:
        body, chars, truncated = _read_text_body(abspath, ext)
        text_body = body
        if body is not None:
            conn.execute(
                """INSERT INTO texts(asset_id, kind, chars, truncated, extracted_at, body)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(asset_id) DO UPDATE SET kind=excluded.kind,
                     chars=excluded.chars, truncated=excluded.truncated,
                     extracted_at=excluded.extracted_at, body=excluded.body""",
                (asset_id, ext.lstrip("."), chars, truncated, now_iso(), body),
            )
            extract_meta["text_chars"] = chars
            if truncated:
                extract_meta["text_truncated"] = True

    if updates or extract_meta:
        row = conn.execute("SELECT meta FROM assets WHERE asset_id=?", (asset_id,)).fetchone()
        try:
            meta = json.loads(row["meta"]) if row and row["meta"] else {}
        except (ValueError, TypeError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        if extract_meta:
            meta.setdefault("extract", {}).update(extract_meta)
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