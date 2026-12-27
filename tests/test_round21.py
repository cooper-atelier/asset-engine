"""tests/test_round21.py — the R21 round: trust/provenance P0s, the
contract P1s, the hygiene P2s (docs/reviews: round-21 agent-feedback
review). Session-side P0s live in test_session.py; the Francis/students/
hero-tier goldens in test_ranking.py. Everything here runs through the
real funnels (CLI main, import_paths, checkout_paths, _tool_*) on the
env fixture corpus."""
import json
import os
import sqlite3

import pytest

from asset_engine import cli as cli_mod
from asset_engine import db as dbmod
from asset_engine import importer as imp_mod
from asset_engine import mcp as mcp_mod
from asset_engine import search as search_mod
from asset_engine import session as sess_mod


def _new_file(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


# ------------------------------------------------- P0-4: config-db warnings

def test_config_temp_db_warnings(env, tmp_path, capsys, monkeypatch):
    """R21 P0-4: a config pointing at a temp dir WITH assets still wins
    — but the warning must ride the STRUCTURED output (agents read
    stdout/JSON, not stderr), the search hints, and doctor's candidate
    list."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("AE_DB", raising=False)
    tdb = tmp_path / "small.db"
    srcdir = tmp_path / "src"
    srcdir.mkdir()
    (srcdir / "one.md").write_text("one file\n", encoding="utf-8")
    assert cli_mod.main(["init", "--db", str(tdb)]) == 0   # persists config
    assert cli_mod.main(["root", "add", "tiny", str(srcdir),
                         "--db", str(tdb)]) == 0
    assert cli_mod.main(["import", str(srcdir / "one.md"), "--root", "tiny",
                         "--db", str(tdb)]) == 0
    capsys.readouterr()
    # no --db, no AE_DB: resolution reaches the config
    assert cli_mod.main(["stats", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["assets"] == 1
    assert any("config db" in w and "temp" in w for w in out["warnings"])
    # the warning rides the search hints too (after the identity line)
    assert cli_mod.main(["search", "--query", "one", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert any("config db" in h for h in out["hints"])
    # doctor names every candidate with its asset count
    assert cli_mod.main(["doctor", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    srcs = {c["source"]: c for c in out["db_candidates"]}
    assert "config" in srcs
    assert os.path.realpath(srcs["config"]["path"]) == os.path.realpath(str(tdb))
    assert srcs["config"]["assets"] == 1
    # the MCP search tool shares the process — same warnings plumbing
    tconn = sqlite3.connect(str(tdb))
    tconn.row_factory = sqlite3.Row
    try:
        r = mcp_mod._tool_search(tconn, {"query": "one"})
        assert any("config db" in h for h in r["hints"])
    finally:
        tconn.close()


# ------------------------------------------------- P1-1: filter diagnosis

def test_filter_diagnosis(env):
    """R21 P1-1: a zero-row result narrowed by a filter must be blamed on
    the FILTER, not on the corpus (the 8-round misjudge class)."""
    conn = env.conn
    resp = search_mod.search_response(conn, query="椭圆", limit=5)
    assert resp["rows"]                      # the corpus has the subject
    resp2 = search_mod.search_response(conn, query="椭圆", era="14th",
                                       limit=5)
    assert resp2["rows"] == []
    hints = " ".join(resp2["hints"])
    assert "the filter, not the corpus" in hints
    assert "meta.era has 0 values" in hints   # the coverage sub-hint
    # --publishable: the rights-coverage hint
    resp3 = search_mod.search_response(conn, query="椭圆", publishable=True,
                                       limit=5)
    assert resp3["rows"] == []
    hints3 = " ".join(resp3["hints"])
    assert "rights row" in hints3
    assert "the filter, not the corpus" in hints3
    # the diagnosis sits right after the db identity line
    assert resp2["hints"][0].startswith("using db")


# ------------------------------------------------- P1-2: row rights + meta

def test_row_rights_fields(env):
    """R21 P1-2: the row carries rights + meta — null license means "no
    rights row", not "checked"."""
    conn = env.conn
    aid = env.asset_at("a.png")
    conn.execute(
        "INSERT INTO rights(asset_id, license, credit, attribution_required,"
        " publishable) VALUES(?,?,?,?,?)", (aid, "CC0", "Dino", 0, 1))
    conn.execute("UPDATE assets SET meta='{\"era\": \"13th\"}' "
                 "WHERE asset_id=?", (aid,))
    conn.commit()
    search_mod.edit_tags(conn, aid, "add", ["subject:r21"])
    resp = search_mod.search_response(conn, tags=["subject:r21"], limit=5)
    row = next(r for r in resp["rows"] if r["asset_id"] == aid)
    assert row["license"] == "CC0"
    assert row["publishable"] == 1
    assert row["attribution_required"] == 0
    assert row["era"] == "13th"
    assert row["medium"] is None
    # an asset without a rights row: nulls, not a missing key
    other = env.asset_at("book/fig/fig01.png")
    search_mod.edit_tags(conn, other, "add", ["subject:r21"])
    resp = search_mod.search_response(conn, tags=["subject:r21"], limit=5)
    row2 = next(r for r in resp["rows"] if r["asset_id"] == other)
    assert row2["license"] is None and "license" in row2


def test_report_rights(env, capsys):
    """R21 P1-2: the coverage report — symmetric with report uncurated."""
    conn = env.conn
    dbp = str(env.tmp_path / "assets.db")
    n_assets = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    aid = env.asset_at("a.png")
    conn.execute("INSERT INTO rights(asset_id, license, publishable) "
                 "VALUES(?, 'CC0', 1)", (aid,))
    conn.commit()
    assert cli_mod.main(["report", "rights", "--json", "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["assets"] == n_assets
    assert out["with_rights"] == 1
    assert out["by_license"][0]["license"] == "CC0"
    assert out["missing_by_category"]


# ------------------------------------------------- P1-3: checkout rights

def test_checkout_rights_warnings(env, tmp_path):
    """R21 P1-3: a blank license cell in CREDITS.md reads as "checked"
    downstream — warnings name the gap, --require-rights refuses."""
    conn = env.conn
    dbp = str(env.tmp_path / "assets.db")
    aid = env.asset_at("a.png")
    credits = str(tmp_path / "CREDITS.md")
    res = imp_mod.checkout_paths(conn, [aid], to=str(tmp_path / "out1"),
                                 credits=credits)
    assert res["checkout"] == 1
    assert res["warnings"] and "no rights row" in res["warnings"][0]
    assert "⚠ no license recorded" in open(credits, encoding="utf-8").read()
    # --require-rights refuses BEFORE any file moves
    with pytest.raises(ValueError, match="require-rights"):
        imp_mod.checkout_paths(conn, [aid], to=str(tmp_path / "out2"),
                               require_rights=True)
    assert os.listdir(tmp_path / "out2") == []
    # the CLI surface: exit 2, clean message
    assert cli_mod.main(["checkout", str(aid), "--to", str(tmp_path / "out4"),
                         "--require-rights", "--db", dbp]) == 2
    # with a rights row: clean checkout, license in the credits
    conn.execute("INSERT INTO rights(asset_id, license, publishable) "
                 "VALUES(?, 'CC0', 1)", (aid,))
    conn.commit()
    res2 = imp_mod.checkout_paths(conn, [aid], to=str(tmp_path / "out3"),
                                  credits=str(tmp_path / "C3.md"))
    assert res2["warnings"] == []
    assert "CC0" in open(tmp_path / "C3.md", encoding="utf-8").read()


# ------------------------------------------------- P1-4: sheet filters

def test_sheet_full_filters(env, tmp_path, capsys):
    """R21 P1-4: the sheet carries the full search filter surface —
    `sheet --query X --media` no longer dies on unrecognized arguments
    (and docs stop sneaking into the sheet unasked)."""
    dbp = str(env.tmp_path / "assets.db")
    conn = env.conn
    # docs on the page -> grey placeholders (the round-6 complaint)
    out1 = tmp_path / "s1.jpg"
    assert cli_mod.main(["sheet", "--query", "椭圆", "--limit", "4",
                         "--out", str(out1), "--json", "--db", dbp]) == 0
    r1 = json.loads(capsys.readouterr().out)
    assert r1["cells"] == 2 and r1["placeholder_cells"] == 2
    # a media asset via tag + --media: real thumb, no placeholder
    aid = env.asset_at("a.png")
    search_mod.edit_tags(conn, aid, "add", ["subject:sh"])
    out2 = tmp_path / "s2.jpg"
    assert cli_mod.main(["sheet", "--tag", "subject:sh", "--media",
                         "--limit", "4", "--out", str(out2), "--json",
                         "--db", dbp]) == 0
    r2 = json.loads(capsys.readouterr().out)
    assert r2["cells"] == 1 and r2["placeholder_cells"] == 0
    # the review's exact case: --media PARSES (the old code: argparse
    # "unrecognized arguments"; the engine now: "nothing to sheet")
    assert cli_mod.main(["sheet", "--query", "椭圆", "--media", "--limit",
                         "4", "--out", str(tmp_path / "s3.jpg"), "--json",
                         "--db", dbp]) == 2
    assert "nothing to sheet" in capsys.readouterr().err


# ------------------------------------------------- P1-5: facets

def test_facets_new_fields(env, capsys):
    """R21 P1-5: era/medium/license/root/namespace + the meta vocabulary."""
    conn = env.conn
    dbp = str(env.tmp_path / "assets.db")
    aid = env.asset_at("a.png")
    conn.execute("INSERT INTO rights(asset_id, license, publishable) "
                 "VALUES(?, 'CC0', 1)", (aid,))
    conn.execute("UPDATE assets SET meta='{\"era\": \"13th\"}' "
                 "WHERE asset_id=?", (aid,))
    conn.commit()
    search_mod.edit_tags(conn, aid, "add", ["style:gothic"])
    assert cli_mod.main(["facets", "--field", "era", "--json",
                         "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["era"][0]["value"] == "13th" and out["era"][0]["n"] == 1
    assert cli_mod.main(["facets", "--field", "license", "--json",
                         "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["license"][0]["value"] == "CC0"
    assert cli_mod.main(["facets", "--field", "namespace", "--json",
                         "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["namespace"]
    assert cli_mod.main(["facets", "--meta-keys", "--json", "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["meta_keys"].get("era") == 1


# ------------------------------------------------- P1-6: subject + bulk

def test_subject_namespace_hint(env):
    """R21 P1-6: --subject on a db with an empty subject: namespace —
    the coverage hint instead of a silent 0 rows (with or without a
    query)."""
    conn = env.conn
    resp = search_mod.search_response(conn, tags=["subject:seal"], limit=3)
    assert resp["rows"] == []
    hints = " ".join(resp["hints"])
    assert "subject: namespace has 0 tags" in hints
    assert "ae tag bulk" in hints
    # with a query: same hint, plus the tags+query shape
    resp2 = search_mod.search_response(conn, query="seal",
                                       tags=["subject:seal"], limit=3)
    assert resp2["rows"] == []
    assert "subject: namespace has 0 tags" in " ".join(resp2["hints"])


def test_tag_bulk(env, tmp_path, capsys):
    """R21 P1-6: the batch entry — one jsonl, one commit (CLI + MCP)."""
    conn = env.conn
    dbp = str(env.tmp_path / "assets.db")
    a = env.asset_at("a.png")
    b = env.asset_at("book/fig/fig01.png")
    f = tmp_path / "tags.jsonl"
    f.write_text(
        # line 1: a BARE tag + ns (the documented bulk shape — an ns
        # applies to the local name, so "seal" + ns=subject stores
        # subject:seal, not subject:subject:seal)
        json.dumps({"refs": [a, b], "tags": ["seal"],
                    "ns": "subject"}) + "\n"
        + json.dumps({"ref": a, "tags": ["style:gothic"]}) + "\n",
        encoding="utf-8")
    res = imp_mod.tag_bulk_file(conn, str(f))
    assert res["added"] == 3 and res["errors"] == []
    names_a = {t["name"] for t in dbmod.tags_of(conn, a)}
    assert {"subject:seal", "style:gothic"} <= names_a
    # CLI + MCP surfaces — R22 N4: the re-run of the SAME file is
    # idempotent, and `added` counts the real attachment delta (0 now)
    assert cli_mod.main(["tag", "bulk", "--from-file", str(f), "--json",
                         "--db", dbp]) == 0
    assert json.loads(capsys.readouterr().out)["added"] == 0
    r = mcp_mod._tool_tag(conn, {"action": "bulk", "file": str(f)})
    assert r["added"] == 0
    # bad line: a clean error, not a traceback
    (tmp_path / "bad.jsonl").write_text("not json\n", encoding="utf-8")
    with pytest.raises(ValueError, match="bad JSON line"):
        imp_mod.tag_bulk_file(conn, str(tmp_path / "bad.jsonl"))


# ------------------------------------------------- P1-7: works + purpose

def test_works_purpose_with_assets(env, tmp_path, capsys):
    """R21 P1-7: checkout --work --purpose lands in the work part note,
    and works report --with-assets generates the publication table."""
    conn = env.conn
    dbp = str(env.tmp_path / "assets.db")
    aid = env.asset_at("book/fig/fig01.png")
    res = imp_mod.checkout_paths(conn, [aid], to=str(tmp_path / "wout"),
                                 work_id=env.work_id,
                                 purpose="upper episode plate")
    assert res["checkout"] == 1
    note = conn.execute(
        "SELECT note FROM work_parts WHERE work_id=? AND asset_id=? "
        "AND role='reference'", (env.work_id, aid)).fetchone()["note"]
    assert "upper episode plate" in note and "used_for" in note
    assert cli_mod.main(["works", "report", str(env.work_id),
                         "--with-assets", "--json", "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["assets"]
    # the asset carries two parts (the convention figure + the checkout
    # reference) — match the checkout's role
    row = next(r for r in out["assets"]
               if r["asset_id"] == aid and r["role"] == "reference")
    assert "upper episode plate" in (row["note"] or "")
    assert "path" in row and "license" in row


# ------------------------------------------------- P1-8: diverse signals

def _dv_doc(tmp_path, rel, text):
    p = tmp_path / "dv" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_diverse_signals(env, tmp_path):
    """R21 P1-8: the fold is not dHash-only — shared provenance, a
    relation edge, or tag-overlap + stem prefix fold too; the kept row
    carries `also`; over-fetch stops the under-fill."""
    conn = env.conn
    # three stem pairs sharing the group tag; pairs differ by pair tag
    # (Jaccard 1/3 < 0.8 across pairs) and are docs (no dHash)
    pairs = [("bookplate-one", "bookplate-two"),
             ("bookplate-x-one", "bookplate-x-two"),
             ("bookplate-y-one", "bookplate-y-two")]
    files = []
    for i, pair in enumerate(pairs):
        for stem in pair:
            files.append((_dv_doc(tmp_path, f"{stem}.md", f"{stem}\n"),
                          f"subject:grp", f"subject:pair{i}"))
    imp_mod.import_paths(conn, [f[0] for f in files], root="corpus",
                         to="dv")
    aids = {}
    for path, grp, pair_tag in files:
        base = os.path.basename(path)
        aid = env.asset_at(f"dv/{base}")
        search_mod.edit_tags(conn, aid, "add", [grp, pair_tag])
        aids[base] = aid
    # R22 N2: the tag+stem signal is opt-in (--diverse-stem) — a real
    # corpus cannot tell same-work crops from a figure series without
    # user intent
    rows = search_mod.search(conn, tags=["subject:grp"], diverse=True,
                             diverse_stem=True, limit=10)
    assert len(rows) == 3                      # three pairs, three kept
    for r in rows:
        assert len(r.get("also", [])) == 1     # folded, not vanished
    # R22 N2: without the opt-in the six docs stay unfolded (the signal
    # is off; dHash/provenance/relations cannot fold them)
    assert len(search_mod.search(conn, tags=["subject:grp"], diverse=True,
                                 limit=10)) == 6
    # over-fetch: limit 3 of six rows still fills (old code: <= 2)
    rows3 = search_mod.search(conn, tags=["subject:grp"], diverse=True,
                              diverse_stem=True, limit=3)
    assert len(rows3) == 3
    # no --diverse: all six
    assert len(search_mod.search(conn, tags=["subject:grp"], limit=10)) == 6

    # provenance: two doc assets, same source_path -> fold (no dHash,
    # stem prefix "prov-" < 8, so ONLY provenance can fold them)
    p1 = _dv_doc(tmp_path, "prov-one.md", "p1\n")
    p2 = _dv_doc(tmp_path, "prov-two.md", "p2\n")
    imp_mod.import_paths(conn, [p1, p2], root="corpus", to="dv")
    a1 = env.asset_at("dv/prov-one.md")
    a2 = env.asset_at("dv/prov-two.md")
    search_mod.edit_tags(conn, a1, "add", ["subject:prov"])
    search_mod.edit_tags(conn, a2, "add", ["subject:prov"])
    conn.execute("INSERT INTO provenance(asset_id, source_path) "
                 "VALUES(?, 'https://commons.example/x.jpg')", (a1,))
    conn.execute("INSERT INTO provenance(asset_id, source_path) "
                 "VALUES(?, 'https://commons.example/x.jpg')", (a2,))
    conn.commit()
    rows = search_mod.search(conn, tags=["subject:prov"], diverse=True,
                             limit=5)
    assert len(rows) == 1 and rows[0]["also"] == [a2]

    # relations: a part-of edge folds the pair
    r1 = _dv_doc(tmp_path, "rel-one.md", "r1\n")
    r2 = _dv_doc(tmp_path, "rel-two.md", "r2\n")
    imp_mod.import_paths(conn, [r1, r2], root="corpus", to="dv")
    b1 = env.asset_at("dv/rel-one.md")
    b2 = env.asset_at("dv/rel-two.md")
    search_mod.edit_tags(conn, b1, "add", ["subject:relpair"])
    search_mod.edit_tags(conn, b2, "add", ["subject:relpair"])
    conn.execute("INSERT INTO relations(src_id, dst_id, type, source) "
                 "VALUES(?,?, 'part-of', 'rule')", (b1, b2))
    conn.commit()
    rows = search_mod.search(conn, tags=["subject:relpair"], diverse=True,
                             limit=5)
    assert len(rows) == 1 and rows[0]["also"] == [b2]


# ------------------------------------------------- P2-2: synonyms hygiene

def test_report_synonyms(env, capsys):
    """R21 P2-2: the vocabulary maintenance report — dead terms listed."""
    dbp = str(env.tmp_path / "assets.db")
    assert cli_mod.main(["report", "synonyms", "--json", "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["terms"] > 0
    # "notre dame" (巴黎圣母院's synonym) has 0 hits in the fixture corpus
    assert "notre dame" in out["dead"]
    # the fixed entry is no longer dead vocabulary
    assert "scolastic" not in out["dead"]


def test_expand_hint(env):
    """R21 P2-2: the zero-row expand hint reports the ACTUAL effect."""
    conn = env.conn
    resp = search_mod.search_response(conn, query="zzz-nothing-here",
                                      expand=True, limit=3)
    assert resp["rows"] == []
    assert any("--expand added" in h and "report synonyms" in h
               for h in resp["hints"])


# ------------------------------------------------- MCP surfaces (R21)

def test_mcp_r21(env, tmp_path):
    """The MCP side of the round: strict refs, the duplicate-open guard,
    gaps + event repair, show's read hiding, tag bulk."""
    conn = env.conn
    s = mcp_mod._tool_session(conn, {"action": "open", "project": "/m/w",
                                     "purpose": "mcp"})
    # strict ref: close 999 errors instead of closing the active session
    with pytest.raises(ValueError, match="no such session"):
        mcp_mod._tool_session(conn, {"action": "close", "session": "999"})
    assert sess_mod.resolve(conn)["session_id"] == s["session_id"]
    # duplicate open guard + allow_multiple
    with pytest.raises(ValueError, match="already open"):
        mcp_mod._tool_session(conn, {"action": "open", "project": "/m/w"})
    s2 = mcp_mod._tool_session(conn, {"action": "open", "project": "/m/w",
                                      "allow_multiple": True,
                                      "purpose": "mcp two"})
    # a deposit without --purpose inherits (the session has a purpose)
    src = _new_file(tmp_path, "m.md", "m\n")
    imp_mod.import_paths(conn, [src], root="corpus", to="m",
                         session=s2["session_uid"])
    evs = [e for e in conn.execute(
        "SELECT * FROM asset_events WHERE kind='deposit'")]
    assert len(evs) == 1
    assert evs[0]["purpose_note"] == "mcp two"      # inherited
    # gaps + the event repair path
    g = mcp_mod._tool_session(conn, {"action": "gaps"})
    assert g["events_without_purpose"] == 0          # inherited, no gap
    # show hides reads by default; all=True brings them back
    aid = evs[0]["asset_id"]
    mcp_mod._tool_get(conn, {"ref": aid})            # a read event
    d = mcp_mod._tool_session(conn, {"action": "show",
                                     "session": s2["session_uid"]})
    assert [e["kind"] for e in d["events"]] == ["deposit"]
    d_all = mcp_mod._tool_session(conn, {"action": "show",
                                         "session": s2["session_uid"],
                                         "all": True})
    assert [e["kind"] for e in d_all["events"]] == ["deposit", "read"]
    # tag bulk through the tool
    a = env.asset_at("a.png")
    f = tmp_path / "t.jsonl"
    f.write_text(json.dumps({"ref": a, "tags": ["subject:seal"]}) + "\n",
                 encoding="utf-8")
    r = mcp_mod._tool_tag(conn, {"action": "bulk", "file": str(f)})
    assert r["added"] == 1 and r["errors"] == []