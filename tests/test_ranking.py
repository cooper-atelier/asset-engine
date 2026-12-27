"""tests/test_ranking.py — the golden ranking set (R13 §2.3 item 4, R18-3).

R18-3: the golden set used to run against the production database and
skipped everywhere else — a ranking regression was invisible on a fresh
checkout. Now it builds its own fixture corpus mirroring the production
shapes (tagged photos/plates, untagged book figures, docs, hash-named
SVG caches) and resolves expectations from the fixture itself, so it
runs in any environment, CI included. (The production-DB variant it
replaces measured R@10 1.0 / MRR 0.94 / hero pins exact.)

Covered: golden recall + MRR, the hero prior pins (Paris/king burial),
the R18-1 curation signal (hash-named SVG caches stop outranking real
material under --hero), the R18-2 curated filter + report, CJK recall
parity + the R18-6 batched rank score (path evidence over body, and no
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

# (file under the fixture root, subject tags) — the photos/plates are the
# "real material"; names carry the query terms the way production paths do.
MATERIAL = [
    ("photos/01_rose-window-north-transept.jpg", ["style:gothic", "subject:rose-window"]),
    ("photos/02_seal-impression-municipal.jpg", ["subject:seal"]),
    ("photos/03_seal-matrix-and-impression.jpg", ["subject:seal"]),
    ("photos/04_wax-seal-universitas.png", ["subject:seal"]),
    ("photos/05_papal-bulla-innocent-iv.jpg", ["subject:papal-bull"]),
    ("photos/06_meeting-of-doctors-university-of-paris.jpg",
     ["subject:university"]),
    ("photos/07_university-bologna-san-sigismondo.jpg",
     ["subject:university", "subject:bologna"]),
    ("photos/08_university-bologna-palazzo-malvezzi.jpg",
     ["subject:university", "subject:bologna"]),
    ("photos/09_university-bologna-anatomy-theatre.jpg",
     ["subject:university", "subject:bologna"]),
    ("photos/10_wine-merchant-de-universo.jpg",
     ["subject:manuscript"]),
    ("photos/11_st-thomas-aquinas.jpg", []),
    ("photos/12_saint-louis-and-the-pope.jpg", []),
    ("photos/13_book-of-hours-horas.jpg", ["style:gothic"]),
    ("photos/14_gratian-decretum-tree.jpg", []),
    ("photos/15_king-edward-iv-portrait.jpg", []),
    ("plates/16_nave-preview.png", ["subject:cathedral"]),
    # R21 P2-2: the --expand plural-stem target — "students" reaches it
    # via student -> scholastic (the dead scolastic/studentes entry used
    # to leave the bridge unreachable)
    ("photos/18_scholastic-register.jpg", ["subject:scholastic"]),
]

# Book figures: untagged, kind=image — the burial mass (real corpus:
# 11k math figures between a photo and its query).
FIGURES = ([f"figs/fig-paris-{i:02d}.png" for i in range(1, 21)]
           + [f"figs/fig-king-{i:02d}.png" for i in range(1, 8)])

# Hash-named SVG caches under a path carrying "Book" — the R18-1 pollution
# case (real corpus: 1,116 untagged manim SVGs outranking photos on "book").
SVG_CACHE = [f"Book_exports/texts/{h}.svg" for h in (
    "015f6582a5e98511", "02ab9c3d4e5f6071", "aa11bb22cc33dd44",
    "ee55ff66aa77bb88", "cc99dd00ee11ff22")]

DOCS = {
    "books/intro.md": "# 大学\n\n大学的兴起：石头的座堂，砌成拱顶与回廊。\n",
    "books/notes.md": "# Notes\n\nmedieval notes on the university.\n",
    "photos/17_vault-砌成墙.jpg": None,  # path carries 砌成 (R18-6 evidence)
    # R21 P1-9: the whole-word vs substring pair — "Francis" must not
    # rank francisco-rizi (prefix hit) above francis (token hit)
    "books/francis.md": "# Francis\n\nfrancis of the chapter.\n",
    "books/francisco-rizi.md": "# Francisco Rizi\n\nfrancisco rizi painting.\n",
}

GOLDEN = [
    ("rose window", "photos/01_rose-window-north-transept.jpg"),
    ("seal", "photos/02_seal-impression-municipal.jpg"),
    ("cathedral", "plates/16_nave-preview.png"),
    ("papal bull", "photos/05_papal-bulla-innocent-iv.jpg"),
    ("university", "photos/06_meeting-of-doctors-university-of-paris.jpg"),
    ("manuscript", "photos/10_wine-merchant-de-universo.jpg"),
    ("wine", "photos/10_wine-merchant-de-universo.jpg"),
    ("thomas aquinas", "photos/11_st-thomas-aquinas.jpg"),
    ("saint louis", "photos/12_saint-louis-and-the-pope.jpg"),
    ("gothic", "photos/01_rose-window-north-transept.jpg"),
    ("bologna", "photos/07_university-bologna-san-sigismondo.jpg"),
    ("book of hours", "photos/13_book-of-hours-horas.jpg"),
]

# query -> every fixture file whose name/tag/path carries the term(s)
EXPECTED = {
    "rose window": ["photos/01_rose-window-north-transept.jpg"],
    "seal": ["photos/02_seal-impression-municipal.jpg",
             "photos/03_seal-matrix-and-impression.jpg",
             "photos/04_wax-seal-universitas.png"],
    "cathedral": ["plates/16_nave-preview.png"],
    "papal bull": ["photos/05_papal-bulla-innocent-iv.jpg"],
    "university": ["photos/06_meeting-of-doctors-university-of-paris.jpg",
                   "photos/07_university-bologna-san-sigismondo.jpg",
                   "photos/08_university-bologna-palazzo-malvezzi.jpg",
                   "photos/09_university-bologna-anatomy-theatre.jpg"],
    "manuscript": ["photos/10_wine-merchant-de-universo.jpg"],
    "wine": ["photos/10_wine-merchant-de-universo.jpg"],
    "thomas aquinas": ["photos/11_st-thomas-aquinas.jpg"],
    "saint louis": ["photos/12_saint-louis-and-the-pope.jpg"],
    "gothic": ["photos/01_rose-window-north-transept.jpg",
               "photos/13_book-of-hours-horas.jpg"],
    "bologna": ["photos/07_university-bologna-san-sigismondo.jpg",
                "photos/08_university-bologna-palazzo-malvezzi.jpg",
                "photos/09_university-bologna-anatomy-theatre.jpg"],
    "book of hours": ["photos/13_book-of-hours-horas.jpg"],
}


@pytest.fixture(scope="module")
def gold(tmp_path_factory):
    base = tmp_path_factory.mktemp("golden")
    root = base / "corpus"
    # Unique payload per file — identical bytes would sha256-dedupe into
    # one asset with many locations (the fixture trap, round 1).
    def blob(rel):
        return b"\x89PNG\r\n\x1a\n" + rel.encode() + b"\x00" * 24

    for rel, _ in MATERIAL:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(blob(rel))
    for rel in FIGURES + SVG_CACHE + list(DOCS):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if rel.endswith(".svg"):
            p.write_text(f"<svg xmlns='http://www.w3.org/2000/svg' "
                         f"id='{rel}'/>", encoding="utf-8")
        elif rel.endswith(".md"):
            p.write_text(DOCS[rel], encoding="utf-8")
        else:
            p.write_bytes(blob(rel))

    db_path = base / "assets.db"
    conn = dbmod.init_db(db_path)
    conn.execute("INSERT INTO roots(name, path, label) VALUES('corpus', ?, ?)",
                 (str(root), str(root)))
    conn.commit()
    scan_mod.scan(conn)

    # kinds/categories the way production classifies them (photos/plates/
    # figures/svg caches), then subject tags — refreshed into FTS after.
    for rel, kind, cat in (
            *[(r, "photo", "photos") for r, _ in MATERIAL if r.startswith("photos")],
            *[(r, "plate", "plates") for r, _ in MATERIAL if r.startswith("plates")],
            *[(r, "image", "figures") for r in FIGURES],
            *[(r, "vector", "svg") for r in SVG_CACHE]):
        conn.execute(
            "UPDATE assets SET kind=?, category=? WHERE asset_id IN "
            "(SELECT asset_id FROM locations WHERE path=?)",
            (kind, cat, str(root / rel)))
    # 17_vault-砌成墙.jpg sits outside the photos/ prefix rule
    conn.execute(
        "UPDATE assets SET kind='photo', category='photos' WHERE asset_id IN "
        "(SELECT asset_id FROM locations WHERE path=?)",
        (str(root / "photos/17_vault-砌成墙.jpg"),))

    def add_tag(asset_id: int, name: str) -> None:
        ns, local = split_tag(name)
        ns = "" if ns == "tag" else ns
        t = conn.execute(
            "SELECT tag_id FROM tags WHERE namespace=? AND norm=?",
            (ns, norm_tag(local))).fetchone()
        if t is None:
            t_id = conn.execute(
                "INSERT INTO tags(namespace, name, norm) VALUES(?,?,?)",
                (ns, name, norm_tag(local))).lastrowid
        else:
            t_id = t["tag_id"]
        conn.execute("INSERT OR IGNORE INTO asset_tags(asset_id, tag_id) "
                     "VALUES(?,?)", (asset_id, t_id))

    touched = []
    for rel, tags in MATERIAL:
        row = conn.execute(
            "SELECT asset_id FROM locations WHERE path=?",
            (str(root / rel),)).fetchone()
        aid = row["asset_id"]
        for name in tags:
            add_tag(aid, name)
        touched.append(aid)
    row = conn.execute(
        "SELECT asset_id FROM locations WHERE path=?",
        (str(root / "photos/17_vault-砌成墙.jpg"),)).fetchone()
    touched.append(row["asset_id"])
    conn.commit()

    ids = {}
    for r in conn.execute("SELECT asset_id, path FROM locations"):
        ids[os.path.basename(r["path"])] = r["asset_id"]
    all_ids = [r["asset_id"] for r in conn.execute("SELECT asset_id FROM assets")]
    search_mod.refresh_fts(conn, all_ids)
    conn.commit()

    yield SimpleNamespace(conn=conn, root=root, ids=ids, db_path=db_path,
                          n_assets=len(all_ids))
    conn.close()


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
    """R17-1 + R18-1: the burial cases — a photo behind 20 book figures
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
    """R18-1: hash-named SVG caches match 'book' via their PATH and would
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
    # R18 P0-4: hints[0] is the db identity line
    actions = [h for h in resp["hints"] if not h.startswith("using db")]
    assert actions and "none hero" in actions[0]


def test_curated_filter(gold, capsys):
    """R18-2: --curated keeps tag/description/rating rows only — the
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
    """R12-1/R13/R18-6: CJK recall parity (the bigram/LIKE path can only
    add rows), scored rows exist, path evidence (砌成 in a photo name)
    outranks body-only evidence, and the rank evidence table is dropped
    after the query."""
    rows = search_mod.search(gold.conn, query="大学", limit=5000)
    body_hits = gold.conn.execute(
        "SELECT COUNT(*) FROM texts WHERE body LIKE ?", ("%大学%",)
    ).fetchone()[0]
    assert len(rows) >= body_hits              # recall parity+ (R12-1)
    assert any(r["score"] is not None for r in rows)

    rows = search_mod.search(gold.conn, query="砌成", media=True, limit=10)
    assert rows[0]["asset_id"] == gold.ids["17_vault-砌成墙.jpg"]

    leaked = gold.conn.execute(
        "SELECT COUNT(*) FROM sqlite_temp_master WHERE name='_rank_ev'"
    ).fetchone()[0]
    assert leaked == 0                         # R18-6: dropped after use


def test_coverage_shape(gold):
    """R17-4a: a subject the corpus truly lacks (students — 0 media
    hits) gets the external-fetch guidance, not 'try --media'."""
    resp = search_mod.search_response(gold.conn, query="students", media=True,
                                      limit=10)
    assert resp["media_hits"] == 0
    actions = [h for h in resp["hints"] if not h.startswith("using db")]
    assert actions and "fetch externally" in actions[0]

# ------------------------------------------------- R21: the feedback golden set

def test_exact_substring_demotion(gold):
    """R21 P1-9: whole-word beats substring by default — `Francis` no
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
    """R21 P2-2: `students` reaches the scholastic register via the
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
    """R21 P2-1: under a media/hero preset, curated hero rows rank above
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
    """R21 P1-9 tail: --exact empties the result while the prefix
    default fills it — the hint says the filter, not the corpus."""
    resp = search_mod.search_response(gold.conn, query="franci",
                                      exact=True, limit=5)
    assert resp["rows"] == []
    hints = " ".join(resp["hints"])
    assert "without --exact" in hints
    assert "the exact-token filter emptied" in hints
