"""tests/test_body_index.py — the v5 body-layer bigram index.

CJK body terms probe unicode61 as one whole-run token and used to fall
to a LIKE whose cost scales with the corpus, not --limit. The bodies
are pre-split into overlapping bigrams (the reference retrieval model:
any bigram matches, bm25 ranks by how many), the MATCH is primary, and
the body LIKE is demoted to drift diagnostics.
"""

from __future__ import annotations

from asset_engine import db as dbmod
from asset_engine import scan as scan_mod
from asset_engine import search as search_mod


def _doc(env, name: str, text: str) -> int:
    p = env.root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    scan_mod.scan(env.conn, roots=["corpus"])
    return env.asset_at(name)


def test_migration_v5_populates(env):
    assert dbmod.db_version(env.conn) == 5
    n_texts = env.conn.execute(
        "SELECT COUNT(*) FROM texts WHERE body IS NOT NULL").fetchone()[0]
    n_idx = env.conn.execute(
        "SELECT COUNT(*) FROM assets_body_fts").fetchone()[0]
    assert n_texts >= 1 and n_idx == n_texts


def test_midrun_cjk_via_bigram(env):
    """玫瑰窗 inside a long run — the unicode61 probe takes the whole
    run and misses; the body-bigram index matches mid-run and the row
    carries a bm25_bigram score."""
    aid = _doc(env, "book/ch02.md",
               "# 玫瑰窗\n\n南耳堂有一扇巨大的玫瑰窗，北耳堂也有一扇。\n")
    resp = search_mod.search_response(env.conn, query="玫瑰窗")
    ids = [r["asset_id"] for r in resp["rows"]]
    assert aid in ids
    row = next(r for r in resp["rows"] if r["asset_id"] == aid)
    assert row["score_parts"]["bm25_bigram"] is not None


def test_natural_language_question(env):
    """One term (no spaces) whose content bigrams are scattered across
    the doc: 二战/开始 present, the connective bigrams not. Pre-v5 the
    LIKE '%whole sentence%' returned 0 rows; the OR model hits."""
    aid = _doc(env, "book/ch03.md",
               "这场战争爆发于1939年，标志着第二次世界大战的开始，"
               "各国先后参战。\n")
    resp = search_mod.search_response(env.conn, query="二战是什么时候开始的")
    assert aid in [r["asset_id"] for r in resp["rows"]]


def test_like_scan_flag_dropped(env):
    """A CJK term the body index covers no longer rides the LIKE tier —
    the slow-query guard reports it."""
    _doc(env, "book/ch04.md", "# 几何\n\n几何学的一章。\n")
    stats: dict = {}
    search_mod.search(env.conn, query="几何", stats=stats)
    assert stats["like_scan"] is False
    assert isinstance(stats["ms"], float)
    # --substring keeps the LIKE tier (explicit substring semantics)
    stats2: dict = {}
    search_mod.search(env.conn, query="几何", substring=True, stats=stats2)
    assert stats2["like_scan"] is True
    # a single char has no bigram coverage — LIKE tier
    stats3: dict = {}
    search_mod.search(env.conn, query="椭", stats=stats3)
    assert stats3["like_scan"] is True


def test_check_fts_body_drift(env):
    aid = _doc(env, "book/ch05.md", "# 笔记\n\n笔记的一章。\n")
    env.conn.execute("DELETE FROM assets_body_fts WHERE rowid=?", (aid,))
    env.conn.commit()
    rep = dbmod.check_fts(env.conn)
    assert rep["body_missing"] >= 1
    assert aid in rep["body_sample"]
    assert rep.get("hint") == "ae db reindex-fts"
    search_mod.reindex_body_fts(env.conn)
    env.conn.commit()
    rep2 = dbmod.check_fts(env.conn)
    assert rep2["body_missing"] == 0
    assert rep2["body_rows"] == rep2["body_expected"]


def test_reindex_body_idempotent(env):
    n1 = search_mod.reindex_body_fts(env.conn)
    n2 = search_mod.reindex_body_fts(env.conn)
    assert n1 == n2 >= 1


def test_gc_takes_body_rows(env):
    """gc's pre-check counts the body rows too (the delete is symmetric
    with assets_desc_fts)."""
    aid = _doc(env, "book/ch06.md", "# 笔记二\n\n笔记二的一章。\n")
    env.conn.execute(
        "UPDATE assets SET status='missing', lifecycle='superseded' "
        "WHERE asset_id=?", (aid,))
    env.conn.execute(
        "UPDATE locations SET note='gone' WHERE asset_id=?", (aid,))
    env.conn.commit()
    rep = dbmod.gc_assets(env.conn, days=0, dry_run=True)
    assert aid in rep["asset_ids"]
    assert rep["rows"]["assets_body_fts"] == 1


def test_any_flag_and_and_kill_hint(env):
    """Two terms that each have hits but share no row: AND returns 0
    with the AND-kill diagnosis; --any returns both."""
    _doc(env, "x_note.md", "笔记的一章\n")
    # 椭圆 hits ch01.md (fixture), 笔记 hits x_note.md — no shared row
    resp = search_mod.search_response(env.conn, query="笔记 椭圆")
    assert resp["rows"] == []
    assert any("AND-combined" in h and "--any" in h for h in resp["hints"]), \
        resp["hints"]
    resp2 = search_mod.search_response(env.conn, query="笔记 椭圆", any_=True)
    assert len(resp2["rows"]) >= 2


def test_any_cli_and_mcp(env, tmp_path, capsys):
    from asset_engine import cli, mcp
    _doc(env, "x_note2.md", "笔记三的一章\n")
    dbp = str(env.tmp_path / "assets.db")
    rc = cli.main(["--db", dbp, "search", "--query", "笔记三 椭圆",
                   "--any", "--json"])
    assert rc == 0
    resp = __import__("json").loads(capsys.readouterr().out)
    assert len(resp["rows"]) >= 2
    mcp_resp = mcp.TOOL_FUNCS["search"](
        env.conn, {"query": "笔记三 椭圆", "any": True})
    assert len(mcp_resp["rows"]) >= 2


def test_any_latin_mixed_no_crash(env, capsys):
    """--any over bare probe terms (a Latin hit + an index miss)
    crashed branch A — FTS5 rejects a bare MATCH inside an OR-branch of
    a join WHERE ("unable to use function MATCH in the requested
    context"). The shape --any exists for: long natural-language
    queries almost always carry a term the index lacks."""
    from asset_engine import cli, mcp
    import json as _json
    dbp = str(env.tmp_path / "assets.db")
    scene = env.asset_at("book/scripts/scene.py")
    for extra in ([], ["--expand"], ["--exact"]):
        rc = cli.main(["--db", dbp, "search", "--query", "scene zzzznope",
                       "--any", "--json", *extra])
        assert rc == 0, extra
        resp = _json.loads(capsys.readouterr().out)
        assert resp["rows"], extra
        assert scene in [r["asset_id"] for r in resp["rows"]], extra
    # the miss term still kills the AND form (no --any)
    cli.main(["--db", dbp, "search", "--query", "scene zzzznope", "--json"])
    assert _json.loads(capsys.readouterr().out)["rows"] == []
    # the media/hero hit-count path (_hit_count) had the same bare MATCH
    rc = cli.main(["--db", dbp, "search", "--query", "scene zzzznope",
                   "--any", "--media", "--json"])
    assert rc == 0
    mcp_resp = mcp.TOOL_FUNCS["search"](env.conn,
                                        {"query": "scene zzzznope",
                                         "any": True})
    assert mcp_resp["rows"]


def test_mixed_cjk_latin_membership(env, capsys):
    """--any membership half: branch B's membership list dropped the
    bare probe terms — a mixed CJK+Latin AND query never enforced the
    Latin term (it rode only through the score). Annotate scene.py's
    body with 椭圆: exactly that asset matches both terms."""
    from asset_engine import cli
    import json as _json
    dbp = str(env.tmp_path / "assets.db")
    scene = env.asset_at("book/scripts/scene.py")
    tf = env.tmp_path / "annot.md"
    tf.write_text("椭圆曲线的一章\n", encoding="utf-8")
    assert cli.main(["--db", dbp, "annotate", str(scene),
                     "--text-file", str(tf)]) == 0
    capsys.readouterr()
    rc = cli.main(["--db", dbp, "search", "--query", "椭圆 scene",
                   "--json"])
    assert rc == 0
    resp = _json.loads(capsys.readouterr().out)
    assert [r["asset_id"] for r in resp["rows"]] == [scene]


def test_desc_layer_no_body_double_count(env, capsys):
    """_desc_text bigrammed the BODY into the desc index — a
    desc-layer asset's own body was scored twice (bm25_bigram +
    bm25_desc from the same chars, ~2x vs its non-desc twins). The
    desc layer now holds manifest_desc + tags + path only."""
    from asset_engine import cli
    import json as _json
    dbp = str(env.tmp_path / "assets.db")
    ch = env.asset_at("book/ch01.md")
    env.conn.execute("UPDATE assets SET meta=? WHERE asset_id=?",
                     (_json.dumps({"manifest_desc": "a chapter note"}), ch))
    env.conn.commit()
    search_mod.upsert_desc_row(env.conn, ch)
    env.conn.commit()
    rc = cli.main(["--db", dbp, "search", "--query", "椭圆", "--json"])
    assert rc == 0
    resp = _json.loads(capsys.readouterr().out)
    row = next(r for r in resp["rows"] if r["asset_id"] == ch)
    assert row["score_parts"]["bm25_bigram"] is not None  # body index
    assert row["score_parts"]["bm25_desc"] is None        # no body in desc


def test_score_parts_factors_invariant(env, capsys):
    """score = sum(score_parts) x prior x substring_demote —
    the demote factor now rides score_parts (parts summed to -50.58
    while score was -25.29 with no field explaining the x0.5)."""
    from asset_engine import cli
    import json as _json
    dbp = str(env.tmp_path / "assets.db")
    a = env.asset_at("a.png")
    b = env.asset_at("book/fig/fig01.png")
    for aid, tag in ((a, "francis"), (b, "francisco-rizi")):
        assert cli.main(["--db", dbp, "tag", "add", str(aid), tag]) == 0
    capsys.readouterr()
    for extra in ([], ["--media"]):
        rc = cli.main(["--db", dbp, "search", "--query", "francis",
                       "--json", *extra])
        assert rc == 0
        resp = _json.loads(capsys.readouterr().out)
        by = {r["asset_id"]: r for r in resp["rows"]}
        assert a in by and b in by
        for r in (by[a], by[b]):
            parts = r["score_parts"]
            s = sum(v for k, v in parts.items()
                    if k.startswith("bm25") and v is not None)
            f = (parts.get("prior") or 1.0) * (parts.get("substring_demote")
                                               or 1.0)
            assert abs(r["score"] - round(s * f, 2)) < 0.02, (r, parts)
        assert "substring" in by[b].get("why", [])
        assert by[b]["score_parts"].get("substring_demote") == 0.5
        if extra:
            assert by[a]["score_parts"].get("prior") is not None


def test_long_term_truncation_hint(env, capsys):
    """A >256-char term is truncated (SQLite's LIKE matcher
    rejects longer patterns) — the hint must say so."""
    from asset_engine import cli
    import json as _json
    rc = cli.main(["--db", str(env.tmp_path / "assets.db"), "search",
                   "--query", "数学" * 200, "--json"])
    assert rc == 0
    resp = _json.loads(capsys.readouterr().out)
    assert any("truncated to 256" in h for h in resp["hints"])


def test_tag_display_idempotent_prefix(env):
    """Tags store the DISPLAY form (name='subject:zz'), so the
    session snapshot's tag_display(ns, t.name) used to render
    'subject:subject:zz'."""
    from asset_engine import db as dbmod
    from asset_engine import model, session as sess_mod
    assert model.tag_display("subject", "zz") == "subject:zz"
    assert model.tag_display("subject", "subject:zz") == "subject:zz"
    assert model.tag_display("tag", "x") == "x"
    assert model.tag_display("tag", "tag:x") == "tag:x"
    a = env.asset_at("a.png")
    tid = dbmod.ensure_tag(env.conn, "subject:zz", namespace="subject")
    env.conn.execute("INSERT OR IGNORE INTO asset_tags(asset_id, tag_id) "
                     "VALUES(?,?)", (a, tid))
    env.conn.commit()
    assert sess_mod.tag_snapshot(env.conn, a) == ["subject:zz"]


def test_kind_alias_only_without_kind_match(env, capsys):
    """A --kind value naming a CATEGORY is a category alias ONLY when
    no asset carries it as a kind — the corpus finding: category='photo'
    shadowed kind='photo' and the 537 photos filtered down to the
    handful whose category happened to be 'photo'."""
    from asset_engine import cli
    import json as _json
    dbp = str(env.tmp_path / "assets.db")
    a = env.asset_at("a.png")            # kind=image
    md = env.asset_at("book/ch01.md")   # kind=doc
    env.conn.execute("UPDATE assets SET category='image' WHERE asset_id=?",
                     (md,))
    env.conn.commit()
    rc = cli.main(["--db", dbp, "search", "--kind", "image", "--json"])
    assert rc == 0
    resp = _json.loads(capsys.readouterr().out)
    ids = {r["asset_id"] for r in resp["rows"]}
    # kind branch wins — every kind=image asset, not just the
    # category='image' doc that used to shadow it
    assert a in ids and md not in ids


def test_body_bigram_expr_shape():
    assert search_mod.body_bigram_expr("玫瑰窗") == '"玫瑰" OR "瑰窗"'
    assert search_mod.body_bigram_expr("rose 玫瑰窗") == '"玫瑰" OR "瑰窗"'
    assert search_mod.body_bigram_expr("rose") is None
    assert search_mod.body_bigram_expr("椭") is None
    # dedup + cap
    e = search_mod.body_bigram_expr("一一一一一")
    assert e == '"一一"'