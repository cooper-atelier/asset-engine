"""tests/test_ranking.py — the golden ranking set.

The golden set used to run against the production database and
skipped everywhere else — a ranking regression was invisible on a fresh
checkout. Now it builds its own fixture corpus mirroring the production
shapes (tagged photos/plates, untagged book figures, docs, hash-named
SVG caches) and resolves expectations from the fixture itself, so it
runs in any environment, CI included. (The production-DB variant it
replaces measured R@10 1.0 / MRR 0.94 / hero pins exact.)

Covered: golden recall + MRR, the hero prior pins (Paris/king burial),
the curation signal (hash-named SVG caches stop outranking real
material under --hero), the curated filter + report, CJK recall
parity + the batched rank score (path evidence over body, and no
_rank_ev leak).
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from asset_engine import cli as cli_mod  # noqa: E402
from asset_engine import db as dbmod  # noqa: E402
from asset_engine import scan as scan_mod  # noqa: E402
from asset_engine import search as search_mod  # noqa: E402
from asset_engine.model import norm_tag, split_tag  # noqa: E402

from eval.golden import (  # noqa: E402  — the public golden set
    MATERIAL, FIGURES, SVG_CACHE, DOCS, GOLDEN, EXPECTED, build_golden,
)


@pytest.fixture(scope="module")
def gold(tmp_path_factory):
    env = build_golden(tmp_path_factory.mktemp("golden"))
    yield env
    env.conn.close()


def _ids(gold, *rels):
    return {gold.ids[os.path.basename(r)] for r in rels}


def _top(gold, query, limit=10):
    rows = search_mod.search(gold.conn, query=query, media=True, limit=limit)
    return [r["asset_id"] for r in rows]


def test_golden_recall_and_mrr(gold):
    """R@10 >= 0.9 and MRR >= 0.85 across the golden set (fixture
    measures 1.0/1.0; thresholds carry margin for tolerance)."""
    recall, mrr, misses = [], [], []
    for query, anchor in GOLDEN:
        expected = _ids(gold, *EXPECTED[query])
        top = _top(gold, query)
        hits = expected & set(top)
        recall.append(len(hits) / len(expected))
        first = next((i for i, aid in enumerate(top, 1) if aid in expected),
                     None)
        mrr.append(1.0 / first if first else 0.0)
        if not hits:
            misses.append((query, anchor))
    assert not misses, f"golden queries with zero recall: {misses}"
    assert sum(recall) / len(recall) >= 0.9, f"R@10 {sum(recall)/len(recall):.2f}"
    assert sum(mrr) / len(mrr) >= 0.85, f"MRR {sum(mrr)/len(mrr):.2f}"


def test_hero_pins(gold):
    """The burial cases — a photo behind 20 book figures
    (Paris) and 7 (king) leads with the x2 prior, and hero_hits counts
    only CURATED hero rows."""
    paris = search_mod.search(gold.conn, query="Paris", media=True, limit=10)
    assert paris[0]["asset_id"] == gold.ids[
        "06_meeting-of-doctors-university-of-paris.jpg"]
    king = search_mod.search(gold.conn, query="king", media=True, limit=10)
    assert king[0]["asset_id"] == gold.ids["15_king-edward-iv-portrait.jpg"]
    resp = search_mod.search_response(gold.conn, query="Paris", media=True,
                                      limit=10)
    assert resp["media_hits"] == 21          # 1 photo + 20 figures
    assert resp["hero_hits"] == 1            # the photo (curated by name)


def test_hero_curation_signal(gold):
    """Hash-named SVG caches match 'book' via their PATH and would
    outrank real material under the prior — the curated signal drops
    them; hero_hits reports 0 and the hint says so."""
    rows = search_mod.search(gold.conn, query="book", hero=True, limit=10)
    top = rows[0]
    assert top["asset_id"] == gold.ids["13_book-of-hours-horas.jpg"]
    assert not os.path.basename(top["path"]).startswith("015f")
    resp = search_mod.search_response(gold.conn, query="exports", hero=True,
                                      limit=10)
    assert resp["media_hits"] == 5           # the SVG caches themselves
    assert resp["hero_hits"] == 0            # none of them is curated
    # Hints[0] is the db identity line
    actions = [h for h in resp["hints"] if not h.startswith("using db")]
    assert actions and "none hero" in actions[0]


def test_curated_filter(gold, capsys):
    """--curated keeps tag/description/rating rows only — the
    untagged figures drop out; report uncurated counts the same set."""
    rows = search_mod.search(gold.conn, query="paris", media=True,
                             curated=True, limit=50)
    ids = {r["asset_id"] for r in rows}
    assert ids == _ids(gold, "06_meeting-of-doctors-university-of-paris.jpg")

    rc = cli_mod.main(["report", "uncurated", "--json",
                       "--db", str(gold.db_path)])
    assert rc == 0
    rep = json.loads(capsys.readouterr().out)
    tagged = {gold.ids[os.path.basename(r)] for r, tags in MATERIAL if tags}
    assert rep["total"] == gold.n_assets
    assert rep["curated"] == len(tagged)      # the 12 tagged photos+plate
    assert rep["uncurated"] == gold.n_assets - rep["curated"]
    assert rep["coverage_pct"] == round(100.0 * rep["curated"] / rep["total"], 1)


def test_cjk_ranking_and_no_leak(gold):
    """CJK recall parity (the bigram/LIKE path can only
    add rows), scored rows exist, path evidence (砌成 in a photo name)
    outranks body-only evidence, and the rank evidence table is dropped
    after the query."""
    rows = search_mod.search(gold.conn, query="大学", limit=5000)
    body_hits = gold.conn.execute(
        "SELECT COUNT(*) FROM texts WHERE body LIKE ?", ("%大学%",)
    ).fetchone()[0]
    assert len(rows) >= body_hits              # recall parity+
    assert any(r["score"] is not None for r in rows)

    rows = search_mod.search(gold.conn, query="砌成", media=True, limit=10)
    assert rows[0]["asset_id"] == gold.ids["17_vault-砌成墙.jpg"]

    leaked = gold.conn.execute(
        "SELECT COUNT(*) FROM sqlite_temp_master WHERE name='_rank_ev'"
    ).fetchone()[0]
    assert leaked == 0                         # Dropped after use


def test_coverage_shape(gold):
    """A subject the corpus truly lacks (students — 0 media
    hits) gets the external-fetch guidance, not 'try --media'."""
    resp = search_mod.search_response(gold.conn, query="students", media=True,
                                      limit=10)
    assert resp["media_hits"] == 0
    actions = [h for h in resp["hints"] if not h.startswith("using db")]
    assert actions and "fetch externally" in actions[0]

# ------------------------------------------------- the feedback golden set

def test_exact_substring_demotion(gold):
    """Whole-word beats substring by default — `Francis` no
    longer ranks francisco-rizi (prefix hit) above francis (token hit);
    the demoted row says why. --exact stays the hard filter."""
    francis = gold.ids["francis.md"]
    francisco = gold.ids["francisco-rizi.md"]
    rows = search_mod.search(gold.conn, query="Francis", limit=10)
    ids = [r["asset_id"] for r in rows]
    assert francis in ids and francisco in ids
    assert ids.index(francis) < ids.index(francisco)
    frow = next(r for r in rows if r["asset_id"] == francisco)
    assert "substring" in (frow.get("why") or [])
    # the whole-word row is NOT marked
    prow = next(r for r in rows if r["asset_id"] == francis)
    assert "substring" not in (prow.get("why") or [])
    # --exact: the hard filter — prefix-only rows drop out
    rows2 = search_mod.search(gold.conn, query="Francis", exact=True,
                              limit=10)
    assert francisco not in [r["asset_id"] for r in rows2]
    assert francis in [r["asset_id"] for r in rows2]


def test_students_expand_stem(gold):
    """`students` reaches the scholastic register via the
    plural stem + the fixed vocabulary (student -> scholastic); plain
    `students` does not (the dead scolastic/studentes entry used to
    make the bridge unreachable)."""
    aid = gold.ids["18_scholastic-register.jpg"]
    plain = search_mod.search(gold.conn, query="students", limit=20)
    assert aid not in [r["asset_id"] for r in plain]
    exp = search_mod.search(gold.conn, query="students", expand=True,
                            limit=20)
    assert aid in [r["asset_id"] for r in exp]


def test_hero_tier_uncurated(gold):
    """Under a media/hero preset, curated hero rows rank above
    uncurated ones — hash-named SVG caches stop taking the top of the
    page, and the demoted rows say why:uncurated."""
    rows = search_mod.search(gold.conn, query="book", media=True, limit=8)
    ids = [r["asset_id"] for r in rows]
    book13 = gold.ids["13_book-of-hours-horas.jpg"]   # tagged -> curated
    assert book13 in ids
    svg_ids = {gold.ids[f"{h}.svg"] for h in (
        "015f6582a5e98511", "02ab9c3d4e5f6071", "aa11bb22cc33dd44",
        "ee55ff66aa77bb88", "cc99dd00ee11ff22")}
    in_page = [s for s in svg_ids if s in ids]
    assert in_page, "the SVG cache should still be reachable, just ranked"
    assert ids.index(book13) < min(ids.index(s) for s in in_page)
    for r in rows:
        if r["asset_id"] in svg_ids:
            assert "uncurated" in (r.get("why") or [])


def test_exact_zero_row_hint(gold):
    """9 tail: --exact empties the result while the prefix
    default fills it — the hint says the filter, not the corpus."""
    resp = search_mod.search_response(gold.conn, query="franci",
                                      exact=True, limit=5)
    assert resp["rows"] == []
    hints = " ".join(resp["hints"])
    assert "without --exact" in hints
    assert "the exact-token filter emptied" in hints
