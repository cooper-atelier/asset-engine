"""Near-duplicate candidates via dHash (COMPARISON 3.1) — report-only.

Pillow-only dHash (8x8 grayscale gradient, 64 bits) for raster image
assets, cached in ``assets.meta.dhash``.

R5-5 shape: assets with an IDENTICAL hash fold into one ``exact_group``
(first run: 621 solid-colour PNGs shared dHash 0 — C(621,2) per bucket was
the 1 GB blow-up); candidate enumeration runs over unique-hash
representatives only, counts every within-threshold pair as it goes
(``total_pairs``), and keeps the closest ``limit`` in a bounded max-heap
instead of a multi-million-entry set.

Output is candidates, never decisions — no auto-tag, no auto-delete. The
agent reviews groups/pairs and uses the normal surfaces (``ae relate ...
duplicate-of``, ``ae tag add``) to act on them.
"""

from __future__ import annotations

import heapq
import json
import sqlite3

from . import formats

IMAGE_EXTS = tuple(sorted(formats.ext_set(lambda f: f.dhash)))
BUCKET_CAP = 1000   # reps within a bigger bucket are skipped (degenerate)
MEMBERS_SHOWN = 10  # per exact group


def dhash(path: str, hash_size: int = 8) -> int:
    """64-bit difference hash: grayscale (w+1)×w resize, left>right per cell."""
    from PIL import Image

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
                    limit: int | None = 200, seed=None) -> dict:
    # R10-1: the 8x8-bit bucket scheme is multi-index hashing — the
    # pigeonhole bound guarantees every pair with Hamming distance <= 7
    # shares a block. Above 7 the candidate set is silently incomplete
    # (Faiss makes this bound an explicit `nflip` parameter); reject it
    # instead of pretending. `limit=None` = --all (range_search shape).
    # `seed` (R12-6 "find similar"): a ref (id/sha/path) — only pairs
    # containing that asset are kept, so the bounded heap holds the seed's
    # closest matches instead of the library's.
    if threshold > 7:
        raise ValueError(
            f"--threshold {threshold} > 7: the 8x8-bit bucketing only "
            f"guarantees recall for distance <= 7 (pigeonhole bound). "
            f"For wider thresholds use --near --all at 7, or an external "
            f"vector index."
        )
    ph = ",".join("?" * len(IMAGE_EXTS))
    rows = conn.execute(
        f"""SELECT a.asset_id, a.meta, l.path FROM assets a
              JOIN locations l ON l.asset_id=a.asset_id AND l.is_primary=1
             WHERE a.ext IN ({ph})""",
        IMAGE_EXTS,
    ).fetchall()
    hashed = cached = unreadable = 0
    groups: dict[int, list[dict]] = {}  # exact dHash -> members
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
        groups.setdefault(int(dh), []).append(
            {"asset_id": r["asset_id"], "path": r["path"]})
    if dirty:
        conn.commit()

    seed_id = seed_info = None
    if seed is not None:
        from . import search as search_mod
        seed_id = search_mod.resolve_ref(conn, seed)
        if seed_id is None:
            raise ValueError(f"unresolved seed ref: {seed!r}")
        hit = next(((dh, m) for dh, mem in groups.items() for m in mem
                    if m["asset_id"] == seed_id), None)
        if hit is None:
            raise ValueError(
                f"seed asset {seed_id} has no dHash — not an image ext "
                f"({','.join(sorted(IMAGE_EXTS))})?")
        seed_info = {"asset_id": seed_id, "path": hit[1]["path"],
                     "dhash": f"{hit[0]:016x}"}

    # exact-duplicate groups (identical dHash) — reported, never expanded
    exact_groups = [
        {"dhash": f"{h:016x}", "count": len(members),
         "members": members[:MEMBERS_SHOWN], "members_total": len(members)}
        for h, members in groups.items() if len(members) > 1
    ]
    exact_groups.sort(key=lambda g: (-g["count"], g["dhash"]))

    # near-duplicate pairs over unique-hash representatives
    reps = list(groups.keys())
    heap: list = []  # bounded max-heap: (-distance, a, b, path_a, path_b)
    total_pairs = 0
    candidate_pairs = 0
    oversized = 0
    if seed_id is not None:
        # R15-3: seed-only mode enumerates the seed's 8 buckets instead of
        # every bucket pair (5.7M candidates / 3.8 s on a 13k-image
        # library) — same buckets, same first-matching-block dedupe,
        # millisecond scale.
        seed_dh = int(seed_info["dhash"], 16)
        seen_blocks: set[int] = set()
        for i in range(8):
            bkey = (seed_dh >> (8 * i)) & 0xFF
            for h2 in reps:
                if h2 == seed_dh or ((h2 >> (8 * i)) & 0xFF) != bkey:
                    continue
                # dedupe: count a candidate only in the FIRST block it
                # shares with the seed
                if any(((h2 >> (8 * j)) & 0xFF) in seen_blocks
                       for j in range(i)):
                    continue
                candidate_pairs += 1
                d = _hamming(seed_dh, h2)
                if d > threshold:
                    continue
                total_pairs += 1
                aid = groups[h2][0]["asset_id"]
                a, b = min(seed_id, aid), max(seed_id, aid)
                if a == seed_id:
                    pa, pb = seed_info["path"], groups[h2][0]["path"]
                else:
                    pa, pb = groups[h2][0]["path"], seed_info["path"]
                entry = (-d, a, b, pa, pb)
                if limit is None or len(heap) < limit:
                    heapq.heappush(heap, entry)
                elif entry > heap[0]:
                    heapq.heapreplace(heap, entry)
            seen_blocks.add(bkey)
    else:
        for i in range(8):
            buckets: dict[int, list[int]] = {}
            for h in reps:
                buckets.setdefault((h >> (8 * i)) & 0xFF, []).append(h)
            for members in buckets.values():
                if len(members) < 2:
                    continue
                if len(members) > BUCKET_CAP:
                    oversized += 1
                    continue
                for bi in range(len(members)):
                    for bj in range(bi + 1, len(members)):
                        h1, h2 = members[bi], members[bj]
                        # dedupe across buckets: a pair shares several blocks
                        # at d<=7; count/enumerate it only in its FIRST
                        # matching bucket (no seen-set — the old per-asset
                        # set held ~6M tuples and was the 1 GB blow-up)
                        if any(((h1 >> (8 * j)) & 0xFF) == ((h2 >> (8 * j)) & 0xFF)
                               for j in range(i)):
                            continue
                        candidate_pairs += 1
                        d = _hamming(h1, h2)
                        if d <= threshold:
                            a, b = (groups[h1][0]["asset_id"], groups[h2][0]["asset_id"])
                            if a > b:
                                a, b = b, a
                            total_pairs += 1
                            # bounded MAX-heap on distance: key (-d, …) makes
                            # heap[0] the FARTHEST kept pair; replace when the
                            # new pair is closer (-d larger) than heap[0].
                            entry = (-d, a, b, groups[h1][0]["path"], groups[h2][0]["path"])
                            if limit is None or len(heap) < limit:
                                heapq.heappush(heap, entry)
                            elif entry > heap[0]:
                                heapq.heapreplace(heap, entry)
    pairs = [
        {"a": b_, "b": c_, "distance": -d_, "path_a": pa, "path_b": pb}
        for d_, b_, c_, pa, pb in sorted(heap, key=lambda e: (-e[0], e[1], e[2]))
    ]
    return {
        "images": len(rows), "hashed": hashed, "cached": cached,
        "unreadable": unreadable, "threshold": threshold,
        "seed": seed_info,
        "params": {"dhash": 64, "blocks": "8x8bit", "threshold": threshold,
                   "bucket_cap": BUCKET_CAP},  # E.4: index_factory-style echo
        "exact_groups": [] if seed_info else exact_groups,
        "exact_group_assets": sum(g["count"] for g in (exact_groups if not seed_info else [])),
        "candidate_pairs": candidate_pairs,
        "total_pairs": total_pairs,
        "oversized_buckets": oversized,
        "pairs": pairs, "truncated": total_pairs > len(pairs),
    }