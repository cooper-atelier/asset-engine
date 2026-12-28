"""tests/test_cli_guards.py — CLI guards: gaps filter precedence, the
diverse opt-in stem + also-in-sheet + offset, the closed-session seal,
ns-prefix idempotence + the real added count,
N5 prefix-only ranking/hint + subdrop coverage, N6 diagnosis replaces
the coverage hint, N7 the exit-2 convention. Everything through the real
funnels (CLI main, module fns) on the env fixture corpus."""
import json
import os

import pytest

from asset_engine import cli as cli_mod
from asset_engine import db as dbmod
from asset_engine import importer as imp_mod
from asset_engine import search as search_mod
from asset_engine import session as sess_mod
from asset_engine import sheet as sheet_mod


def _db(env):
    return str(env.tmp_path / "assets.db")


def _doc(tmp_path, rel, text):
    p = tmp_path / "r22" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p)


# ------------------------------------------------- N1: gaps filter precedence

def test_gaps_project_since_filter_null_purpose(env, capsys):
    """The sessions-side WHERE needs its parens —
    `purpose IS NULL OR purpose='' AND project LIKE ?` binds the filter
    to the empty-string branch only, so every purpose-less session (the
    exact population gaps exists for) bypassed --project/--since."""
    conn = env.conn
    s1 = sess_mod.open_session(conn, project="/r22/one")   # no purpose
    s2 = sess_mod.open_session(conn, project="/r22/two")
    for s in (s1, s2):
        sess_mod.close_session(conn, s["session_uid"])
    g = sess_mod.gaps(conn, project="/r22/one")
    assert [x["session_uid"] for x in g["sessions"]] == [s1["session_uid"]]
    assert sess_mod.gaps(conn, project="/r22/zzz")["sessions"] == []
    assert sess_mod.gaps(conn, since="2099-01-01")["sessions"] == []
    assert len(sess_mod.gaps(conn)["sessions"]) == 2
    # the CLI surface agrees
    assert cli_mod.main(["session", "gaps", "--project", "/r22/two",
                         "--json", "--db", _db(env)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [x["session_uid"] for x in out["sessions"]] == [s2["session_uid"]]


# ------------------------------------------------- N2: diverse opt-in + offset

def _dv_pairs(tmp_path, conn, env, n=3):
    """n stem pairs sharing one group tag; docs (no dHash), no prov, no
    relations — the ONLY fold signal available is tag+stem."""
    files = []
    for i in range(n):
        for stem in (f"chapterfig-{i}-one", f"chapterfig-{i}-two"):
            files.append((_doc(tmp_path, f"{stem}.md", f"{stem}\n"),
                          "subject:grp", f"subject:pair{i}"))
    imp_mod.import_paths(conn, [f[0] for f in files], root="corpus",
                         to="r22dv")
    for path, grp, pair in files:
        aid = env.asset_at(f"r22dv/{os.path.basename(path)}")
        search_mod.edit_tags(conn, aid, "add", [grp, pair])
    return [env.asset_at(f"r22dv/{os.path.basename(f[0])}") for f in files]


def test_diverse_stem_optin_and_offset(env, tmp_path):
    """Tag+stem folds only with --diverse-stem (a real corpus
    cannot tell same-work crops from a figure series without user
    intent); --diverse + --offset paginates the folded order."""
    conn = env.conn
    aids = _dv_pairs(tmp_path, conn, env, n=3)
    # default: the signal is off — six docs, nothing folds
    assert len(search_mod.search(conn, tags=["subject:grp"], diverse=True,
                                 limit=10)) == 6
    # opt-in: three pairs fold to three
    rows = search_mod.search(conn, tags=["subject:grp"], diverse=True,
                             diverse_stem=True, limit=10)
    assert len(rows) == 3
    assert all(len(r.get("also", [])) == 1 for r in rows)
    # offset paginates the FOLDED order: [2:4) of three kept rows
    page = search_mod.search(conn, tags=["subject:grp"], diverse=True,
                             diverse_stem=True, limit=2, offset=2)
    assert len(page) == 1
    # the sheet carries `also` through to the item (the label line)
    items = sheet_mod.items_from_rows(rows, conn)
    assert items[0]["also"] and items[0]["asset_id"] == rows[0]["asset_id"]


def test_diverse_also_in_sheet_label(env, tmp_path, capsys):
    """A folded row renders as `+N also` in the sheet cell —
    'folded, not vanished' holds at the looking layer."""
    conn = env.conn
    _dv_pairs(tmp_path, conn, env, n=2)
    out = tmp_path / "dv.jpg"
    assert cli_mod.main(["search", "--tag", "subject:grp", "--diverse",
                         "--diverse-stem", "--sheet", str(out), "--json",
                         "--db", _db(env)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["sheet"]["cells"] == 2      # four docs, two kept


# ------------------------------------------------- N3: the closed seal

def test_closed_session_guard(env, tmp_path, capsys):
    """An explicit --session onto a CLOSED session is a post-hoc
    append across the seal boundary — error unless --allow-closed; the
    note/annotate verbs are user intent and stay allowed."""
    conn = env.conn
    dbp = _db(env)
    s = sess_mod.open_session(conn, project="/r22/n3", purpose="p")
    uid = s["session_uid"]
    sess_mod.close_session(conn, uid)
    a = env.asset_at("a.png")
    out = str(tmp_path / "n3out")
    with pytest.raises(ValueError, match="is closed"):
        imp_mod.checkout_paths(conn, [a], to=out, session=uid)
    # opt-in appends
    r = imp_mod.checkout_paths(conn, [a], to=out, session=uid,
                               allow_closed=True)
    assert r["checkout"] == 1
    ev = sess_mod.show(conn, uid, include_reads=True)["events"]
    assert ev and ev[-1]["kind"] == "extract"
    # note/annotate on a closed session: user intent, allowed
    sess_mod.note_session(conn, uid, "post-hoc note")
    sess_mod.annotate_session(conn, uid, purpose="repaired")
    # CLI: exit 2 without the flag, 0 with it
    sess_mod.close_session(conn, uid)
    assert cli_mod.main(["checkout", str(a), "--to", out, "--session", uid,
                         "--db", dbp]) == 2
    capsys.readouterr()
    assert cli_mod.main(["checkout", str(a), "--to", out + "2",
                         "--session", uid, "--allow-closed", "--db",
                         dbp]) == 0
    # import carries it too
    p = _doc(tmp_path, "n3.md", "n3\n")
    assert cli_mod.main(["import", p, "--to", "r22n3", "--session", uid,
                         "--db", dbp]) == 2
    capsys.readouterr()
    assert cli_mod.main(["import", p, "--to", "r22n3", "--session", uid,
                         "--allow-closed", "--db", dbp]) == 0


# ------------------------------------------------- N4: ns-prefix idempotence

def test_tag_ns_prefix_idempotent(env, tmp_path, capsys):
    """Explicit --ns + an already-prefixed name used to produce
    name='subject:subject:zzz' — the --subject filter then missed it.
    Strip the prefix (idempotent); `added` counts the real delta."""
    conn = env.conn
    dbp = _db(env)
    a = env.asset_at("a.png")
    assert cli_mod.main(["tag", "add", str(a), "subject:zzz", "--ns",
                         "subject", "--db", dbp]) == 0
    capsys.readouterr()
    names = {t["name"] for t in dbmod.tags_of(conn, a)}
    assert "subject:zzz" in names
    assert not any(n.startswith("subject:subject:") for n in names)
    # the review's exact shape: --subject finds it
    assert cli_mod.main(["search", "--subject", "zzz", "--json",
                         "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["rows"] and out["rows"][0]["asset_id"] == a
    # bulk with ns + prefixed name: same idempotence
    f = tmp_path / "bulk.jsonl"
    f.write_text(json.dumps({"ref": a, "tags": ["subject:yyy"],
                             "ns": "subject"}) + "\n", encoding="utf-8")
    r = imp_mod.tag_bulk_file(conn, str(f))
    assert r["added"] == 1
    names = {t["name"] for t in dbmod.tags_of(conn, a)}
    assert "subject:yyy" in names
    # re-run: the real delta is 0 (counter)
    assert imp_mod.tag_bulk_file(conn, str(f))["added"] == 0


# ------------------------------------------------- N5: prefix-only ranking

def test_subdrop_under_expand_and_substring(env, tmp_path):
    """Subdrop was collected in exactly one branch (probe-hit,
    no synonyms, no substring) — --expand/--substring silently lost the
    demotion + why:substring. Every probe-hit branch collects now."""
    conn = env.conn
    imp_mod.import_paths(conn, [_doc(tmp_path, "francis-notes.md",
                                     "francis notes\n")],
                         root="corpus", to="r22n5")
    fa = env.asset_at("r22n5/francis-notes.md")     # whole-word hit
    imp_mod.import_paths(conn, [_doc(tmp_path, "francisco-notes.md",
                                     "francisco notes\n")],
                         root="corpus", to="r22n5")
    fb = env.asset_at("r22n5/francisco-notes.md")   # prefix-only
    # default: subdrop collected, B demoted + marked, A ranks above
    rows = search_mod.search(conn, query="francis", limit=10)
    ids = [r["asset_id"] for r in rows]
    assert fa in ids and fb in ids
    assert ids.index(fa) < ids.index(fb)
    why_b = next(r["why"] for r in rows if r["asset_id"] == fb)
    assert "substring" in why_b
    assert "substring" not in next(r["why"] for r in rows
                                   if r["asset_id"] == fa)
    # --substring: the group branch collects too
    rows = search_mod.search(conn, query="francis", substring=True, limit=10)
    why_b = next(r["why"] for r in rows if r["asset_id"] == fb)
    assert "substring" in why_b
    # --expand: the probe+synonyms branch collects too ("students" shape
    # — stem bridge gives the syns; the unit-level guarantee is that
    # _query_groups collects from every branch)
    imp_mod.import_paths(conn, [_doc(tmp_path, "students.md",
                                     "students notes\n")],
                         root="corpus", to="r22n5")
    fs = env.asset_at("r22n5/students.md")
    fts_conds, group_parts, like_parts, terms, desc, subdrop, body_bi = (
        search_mod._query_groups(conn, "students", False, True, False))
    assert subdrop, "the syns branch must collect subdrop"
    rows = search_mod.search(conn, query="students", expand=True, limit=10)
    assert fs in [r["asset_id"] for r in rows]


def test_prefix_only_hint(env, tmp_path, capsys):
    """Golden: the no-whole-word shape — the term has prefix hits
    but no whole-word hits UNDER THESE FILTERS; the page is prefix
    matches and the hint says so (the Francis/Francisco real-db shape:
    the whole-word book rows drop out under --hero)."""
    conn = env.conn
    imp_mod.import_paths(conn, [_doc(tmp_path, "francisco-notes.md",
                                     "francisco notes\n")],
                         root="corpus", to="r22np")
    fb = env.asset_at("r22np/francisco-notes.md")
    # "francisc" prefixes francisco but is not a token anywhere
    rows = search_mod.search(conn, query="francisc", limit=10)
    assert fb in [r["asset_id"] for r in rows]
    resp = search_mod.search_response(conn, query="francisc")
    assert any("no whole-word hit for 'francisc'" in h
               for h in resp["hints"]), resp["hints"]
    # the control: a term WITH a whole-word hit gets no such hint
    resp = search_mod.search_response(conn, query="francisco")
    assert not any("no whole-word hit" in h for h in resp["hints"])


# ------------------------------------------------- N6: diagnosis replaces advice

def test_diagnosis_suppresses_coverage_hint(env, capsys):
    """When the filter diagnosis fired, media_hint's zero-row
    'corpus lacks this subject (fetch externally …)' branch was still
    appended below it — the agent reading the last line went back to
    fetching. Diagnosis replaces, not appends."""
    conn = env.conn
    resp = search_mod.search_response(conn, query="椭圆", era="14th")
    assert resp["rows"] == []
    assert any("the filter, not the corpus" in h or "meta.era" in h
               for h in resp["hints"]), resp["hints"]
    assert not any("fetch externally" in h for h in resp["hints"]), \
        resp["hints"]
    # the control: no diagnosis (no narrowing filter) -> the coverage
    # advice stands. The control term must miss EVERY tier — a mixed
    # term like 椭圆zzzqqq now matches via its CJK bigram (the body
    # index's OR model), so the nonsense has to be pure.
    resp = search_mod.search_response(conn, query="玫瑰窗")
    assert resp["rows"] == []
    assert any("fetch externally" in h for h in resp["hints"])


# ------------------------------------- verification find: the db-exists guard

def test_missing_db_path_errors(env, tmp_path, monkeypatch, capsys):
    """: sqlite CREATES a missing file on connect
    — a typo'd --db or a stale AE_DB silently became an empty 0-asset db
    (the 0-rows-incident family the config path already guards). Only
    `ae init` creates. Found for real: a lingering AE_DB from a copy
    smoke pointed at a deleted db and every read returned 0 rows."""
    dbp = _db(env)
    missing = str(tmp_path / "nope.db")
    assert cli_mod.main(["stats", "--db", missing, "--json"]) == 2
    err = capsys.readouterr().err
    assert "does not exist" in err and "ae init --db" in err
    monkeypatch.setenv("AE_DB", missing)
    assert cli_mod.main(["stats", "--json"]) == 2
    capsys.readouterr()
    # init still creates (--no-save-config: the session fixture already
    # isolates XDG; the flag keeps this test honest without it)
    assert cli_mod.main(["init", "--db", missing, "--no-save-config",
                         "--json"]) == 0
    capsys.readouterr()
    assert os.path.exists(missing)
    # and the existing db is untouched by the guard
    assert cli_mod.main(["stats", "--db", dbp, "--json"]) == 0


# ------------------------------------------------- N7: exit codes

def test_exit_codes_unified(env, tmp_path, capsys):
    """Session/tag-side errors followed main()'s ValueError ->
    exit 2 convention instead of SystemExit's 1."""
    dbp = _db(env)
    assert cli_mod.main(["session", "close", "999", "--json",
                         "--db", dbp]) == 2
    assert cli_mod.main(["session", "annotate", "--event", "99999",
                         "--purpose", "x", "--db", dbp]) == 2
    assert cli_mod.main(["get", "999", "--json", "--db", dbp]) == 2
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json\n", encoding="utf-8")
    assert cli_mod.main(["tag", "bulk", "--from-file", str(bad),
                         "--db", dbp]) == 2


def test_config_dir_isolated_from_real_home():
    """Guard: the conftest session fixture keeps config_dir()
    inside pytest's tmp — if this fails, an init-writing test is
    silently poisoning the real ~/.config/asset-engine/config again
    (the round-6 wrong-DB class: every command warns, every --json
    carries `warnings`, and a temp db WITH assets silently wins)."""
    import tempfile
    from asset_engine import rules
    cfg = rules.config_dir()
    assert "pytest" in cfg or os.path.realpath(cfg).startswith(
        os.path.realpath(tempfile.gettempdir())), cfg