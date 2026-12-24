"""Near-duplicate candidates via dHash (COMPARISON 3.1) — report-only.

Pillow-only dHash (8x8 grayscale gradient, 64 bits) for raster image
assets, cached in ``assets.meta.dhash``. Candidate pairing buckets by the
eight 8-bit blocks of the hash: Hamming distance ≤ 7 forces at least one
block to match exactly (pigeonhole), so only same-bucket pairs need the
Hamming check. Oversized buckets (flat-colour images share degenerate
blocks) are skipped with a count.

Output is candidates, never decisions — no auto-tag, no auto-delete. The
agent reviews pairs and uses the normal surfaces (``ae relate ...
duplicate-of``, ``ae tag add``) to act on them.
"""

from __future__ import annotations

import json
import sqlite3
from itertools import combinations

from PIL import Image

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff")
BUCKET_CAP = 1000  # pairs within a bigger bucket are skipped (degenerate)


def dhash(path: str, hash_size: int = 8) -> int:
    """64-bit difference hash: grayscale (w+1)×w resize, left>right per cell."""
    with Image.open(path) as im:
        im = im.convert("L").resize((hash_size + 1, hash_size))
        px = im.tobytes()  # flat row-major grayscale bytes (getdata is deprecated)
    w = hash_size + 1
    bits = 0
    for r in range(hash_size):
        for c in range(hash_size):
            bits <<= 1
            if px[r * w + c] > px[r * w + c + 1]:
                bits |= 1
    return bits


def _hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def near_duplicates(conn: sqlite3.Connection, threshold: int = 5,
                    limit: int = 200) -> dict:
    ph = ",".join("?" * len(IMAGE_EXTS))
    rows = conn.execute(
        f"""SELECT a.asset_id, a.meta, l.path FROM assets a
              JOIN locations l ON l.asset_id=a.asset_id AND l.is_primary=1
             WHERE a.ext IN ({ph})""",
        IMAGE_EXTS,
    ).fetchall()
    hashed = cached = unreadable = 0
    entries: list[tuple[int, int, str]] = []
    dirty = 0
    for r in rows:
        try:
            meta = json.loads(r["meta"]) if r["meta"] else {}
        except (ValueError, TypeError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        dh = meta.get("dhash")
        if dh is None:
            try:
                dh = dhash(r["path"])
            except (OSError, ValueError):
                unreadable += 1
                continue
            meta["dhash"] = dh
            conn.execute("UPDATE assets SET meta=? WHERE asset_id=?",
                         (json.dumps(meta, ensure_ascii=False), r["asset_id"]))
            hashed += 1
            dirty += 1
            if dirty % 500 == 0:
                # batch the cache commits: one write transaction over the
                # whole hashing phase held the WAL lock for minutes and
                # locked out concurrent writers (import-sidecars et al.)
                conn.commit()
        else:
            cached += 1
        entries.append((r["asset_id"], int(dh), r["path"]))
    if dirty:
        conn.commit()

    # bucket by eight 8-bit blocks; candidate pairs share ≥1 bucket
    by_id = {aid: (dh, path) for aid, dh, path in entries}
    candidates: set[tuple[int, int]] = set()
    oversized = 0
    for i in range(8):
        buckets: dict[int, list[int]] = {}
        for aid, dh, _ in entries:
            buckets.setdefault((dh >> (8 * i)) & 0xFF, []).append(aid)
        for members in buckets.values():
            if len(members) < 2:
                continue
            if len(members) > BUCKET_CAP:
                oversized += 1
                continue
            for a, b in combinations(sorted(members), 2):
                candidates.add((a, b) if a < b else (b, a))

    pairs = []
    for a, b in candidates:
        d = _hamming(by_id[a][0], by_id[b][0])
        if d <= threshold:
            pairs.append({"a": a, "b": b, "distance": d,
                          "path_a": by_id[a][1], "path_b": by_id[b][1]})
    pairs.sort(key=lambda p: (p["distance"], p["a"], p["b"]))
    return {
        "images": len(entries), "hashed": hashed, "cached": cached,
        "unreadable": unreadable, "threshold": threshold,
        "candidate_pairs": len(candidates), "oversized_buckets": oversized,
        "pairs": pairs[:limit], "truncated": len(pairs) > limit,
    }