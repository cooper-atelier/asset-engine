"""tests/test_ranking.py — the golden set (R13 §2.3 item 4).

The review's diagnosis: no ranking tests existed, so weight/prior changes
had no safety net. Twelve material-intent queries with expected asset ids
(path-resolved ground truth from the 大学起源 episodes + the review's own
set), the hero-prior pins (Paris/king), and the R17-4 coverage shape.

Runs against the PRODUCTION database (data/assets.db, gitignored) —
skipped in CI and on fresh checkouts. Thresholds carry margin below the
measured values (R@10 1.0, MRR 0.94, hero pins exact) so small drift is
tolerated but a ranking regression is not.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from asset_engine import search as search_mod  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_DB = os.path.join(REPO, "data", "assets.db")

pytestmark = pytest.mark.skipif(
    not os.path.exists(REAL_DB), reason="real DB (data/assets.db) absent")

# (query, expected hero ids) — expected ids are ground truth: the refs the
# episodes actually used + path-resolved sets (rose-window, seal, bologna,
# book-of-hours, manuscript, gothic-architecture …).
GOLDEN = [
    ("rose window", {32, 33}),
    ("seal", {79, 80, 81, 82, 83}),
    ("cathedral", {32, 151}),
    ("papal bull", {59, 61, 62}),
    ("university", {54, 55, 56, 57, 58}),
    ("manuscript", {85, 87, 117, 119}),
    ("wine", {87}),
    ("thomas aquinas", {49}),
    ("saint louis", {60}),
    ("gothic", {30, 31, 33}),
    ("bologna", {55, 56, 57}),
    ("book of hours", {34, 35, 116}),
]


@pytest.fixture(scope="module")
def conn():
    c = sqlite3.connect(REAL_DB)
    c.row_factory = sqlite3.Row
    yield c
    c.close()


def _top(conn, query, limit=10):
    rows = search_mod.search(conn, query=query, media=True, limit=limit)
    return [r["asset_id"] for r in rows]


def test_golden_recall_and_mrr(conn):
    """R@10 >= 0.9 and MRR >= 0.85 across the golden set (measured:
    R@10 1.0, MRR 0.94 before the thresholds were set)."""
    recall, mrr = [], []
    misses = []
    for query, expected in GOLDEN:
        top = _top(conn, query)
        hits = expected & set(top)
        recall.append(len(hits) / len(expected))
        first = next((i for i, aid in enumerate(top, 1) if aid in expected),
                     None)
        mrr.append(1.0 / first if first else 0.0)
        if not hits:
            misses.append((query, sorted(expected)[:5]))
    assert not misses, f"golden queries with zero recall: {misses}"
    assert sum(recall) / len(recall) >= 0.9, f"R@10 {sum(recall)/len(recall):.2f}"
    assert sum(mrr) / len(mrr) >= 0.85, f"MRR {sum(mrr)/len(mrr):.2f}"


def test_hero_pins(conn):
    """R17-1: the two burial cases from the agent feedback — Paris (1
    photo among 339 book figures) and king (7 photos behind 76 figures)
    must lead with hero kinds now."""
    paris = search_mod.search(conn, query="Paris", media=True, limit=10)
    assert paris[0]["asset_id"] == 54          # was #33 of 340
    king = search_mod.search(conn, query="king", media=True, limit=10)
    assert king[0]["kind"] in search_mod.HERO_KINDS  # was #77
    resp = search_mod.search_response(conn, query="Paris", media=True,
                                      limit=10)
    assert resp["media_hits"] == 340 and resp["hero_hits"] == 1


def test_coverage_shape(conn):
    """R17-4a: a subject the corpus truly lacks (students — 0 media
    hits) gets the external-fetch guidance, not 'try --media'."""
    resp = search_mod.search_response(conn, query="students", media=True,
                                      limit=10)
    assert resp["media_hits"] == 0
    assert resp["hints"] and "fetch externally" in resp["hints"][0]


def test_cjk_desc_ranking(conn):
    """R13 §2.3 + R12-1: CJK queries on the real corpus — 大学 recall
    is at least the body-LIKE count (the desc bigram probe can only add
    rows, never remove), and scored rows exist (probe/desc hits)."""
    rows = search_mod.search(conn, query="大学", limit=5000)
    body_hits = conn.execute(
        "SELECT COUNT(*) FROM texts WHERE body LIKE ?", ("%大学%",)
    ).fetchone()[0]
    assert len(rows) >= body_hits              # recall parity+ (R12-1)
    scored = [r for r in rows if r["score"] is not None]
    assert scored, "no bm25-scored rows at all"