from pathlib import Path

from asset_engine import db as dbmod, search as search_mod


def names(rows):
    return {Path(r["path"]).name for r in rows}


def test_fts_cjk(env):
    rows = search_mod.search(env.conn, query="椭圆")
    assert "ch01.md" in names(rows)


def test_facet_filter(env):
    rows = search_mod.search(env.conn, category="figures")
    assert names(rows) >= {"fig01.png", "scan01.png"}


def test_tag_and_not(env):
    conn = env.conn
    dbmod.add_tag(conn, env.asset_at("book/fig/fig01.png"), "tag:sel", source="manual")
    dbmod.add_tag(conn, env.asset_at("book/fig/scan01.png"), "tag:sel", source="manual")
    dbmod.add_tag(conn, env.asset_at("book/fig/scan01.png"), "tag:noisy", source="manual")
    rows = search_mod.search(conn, tags=["sel"])
    assert names(rows) == {"fig01.png", "scan01.png"}
    rows = search_mod.search(conn, tags=["sel"], tag_not=["noisy"])
    assert names(rows) == {"fig01.png"}


def test_namespace_tag(env):
    conn = env.conn
    dbmod.add_tag(conn, env.asset_at("book/fig/fig01.png"), "gothic", namespace="style")
    rows = search_mod.search(conn, tags=["style:gothic"])
    assert names(rows) == {"fig01.png"}
    # bare tag matches any namespace
    rows = search_mod.search(conn, tags=["gothic"])
    assert names(rows) == {"fig01.png"}


def test_resolve_ref_forms(env):
    conn = env.conn
    aid = env.asset_at("book/ch01.md")
    sha = conn.execute("SELECT sha256 FROM assets WHERE asset_id=?", (aid,)).fetchone()[0]
    assert search_mod.resolve_ref(conn, str(aid)) == aid
    assert search_mod.resolve_ref(conn, sha) == aid
    assert search_mod.resolve_ref(conn, "book/ch01.md") == aid  # root-relative
    assert search_mod.resolve_ref(conn, str(env.root / "book/ch01.md")) == aid  # absolute
    assert search_mod.resolve_ref(conn, "nope") is None


def test_reindex_fts_preserves_bodies(env):
    conn = env.conn
    n = search_mod.reindex_fts(conn)
    assert n == conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    rows = search_mod.search(conn, query="椭圆")
    assert "ch01.md" in names(rows)