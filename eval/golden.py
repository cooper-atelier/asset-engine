"""eval/golden.py — the public golden ranking set.

This used to live inside tests/test_ranking.py and read as private —
it is not: the fixture corpus mirrors the production shapes (tagged
photos/plates, untagged book figures, docs, hash-named SVG caches) and
the expectations resolve from the fixture itself, so the set runs in
any environment, CI included. It ships here as the retrieval benchmark's
fixed anchor; `tests/test_ranking.py` imports it and pins the engine
against it.

The production-DB variant it replaced measured R@10 1.0 / MRR 0.94 /
hero pins exact.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from asset_engine import db as dbmod
from asset_engine import scan as scan_mod
from asset_engine import search as search_mod
from asset_engine.model import norm_tag, split_tag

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
    # The --expand plural-stem target — "students" reaches it
    # via student -> scholastic (the dead scolastic/studentes entry used
    # to leave the bridge unreachable)
    ("photos/18_scholastic-register.jpg", ["subject:scholastic"]),
]

# Book figures: untagged, kind=image — the burial mass (real corpus:
# 11k math figures between a photo and its query).
FIGURES = ([f"figs/fig-paris-{i:02d}.png" for i in range(1, 21)]
           + [f"figs/fig-king-{i:02d}.png" for i in range(1, 8)])

# Hash-named SVG caches under a path carrying "Book" — the pollution
# case (real corpus: 1,116 untagged manim SVGs outranking photos on "book").
SVG_CACHE = [f"Book_exports/texts/{h}.svg" for h in (
    "015f6582a5e98511", "02ab9c3d4e5f6071", "aa11bb22cc33dd44",
    "ee55ff66aa77bb88", "cc99dd00ee11ff22")]

DOCS = {
    "books/intro.md": "# 大学\n\n大学的兴起：石头的座堂，砌成拱顶与回廊。\n",
    "books/notes.md": "# Notes\n\nmedieval notes on the university.\n",
    "photos/17_vault-砌成墙.jpg": None,  # path carries 砌成
    # The whole-word vs substring pair — "Francis" must not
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


def build_golden(base: Path):
    """Materialize the fixture corpus under `base` + init/scan/classify/
    tag it; returns SimpleNamespace(conn, root, ids, db_path, n_assets).
    The caller closes the connection."""
    base = Path(base)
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

    return SimpleNamespace(conn=conn, root=root, ids=ids, db_path=db_path,
                           n_assets=len(all_ids))