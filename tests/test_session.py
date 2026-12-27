"""P0/P2 session journal: hooks, resolution, verbs, gaps, find,
mid-session relates.

Design: docs/design/session-journal.md — pi journals the conversation; the
engine journals the asset events of the conversation plus a pointer back to
it. Every test here exercises the journal through the real funnels
(import_paths / checkout_paths / asset_bundle), not mocks.
"""
import json
import os

import pytest

from asset_engine import cli as cli_mod
from asset_engine import importer as imp_mod
from asset_engine import mcp as mcp_mod
from asset_engine import search as search_mod
from asset_engine import session as sess_mod


def _events(conn, session_id=None):
    sql = "SELECT * FROM asset_events"
    args = []
    if session_id is not None:
        sql += " WHERE session_id=?"
        args.append(session_id)
    return [dict(r) for r in conn.execute(sql + " ORDER BY event_id", args)]


def _new_file(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


# ------------------------------------------------------------------ hooks

def test_deposit_hook_implicit_session(env, tmp_path):
    """A bare import with no session opens one implicitly (project = cwd)
    and journals the deposit with a tags snapshot."""
    conn = env.conn
    src = _new_file(tmp_path, "gift.md", "a gift deposit\n")
    res = imp_mod.import_paths(conn, [src], root="corpus", to="gifts",
                               tags=["gift"])
    assert res["imported"] == 1
    sessions = conn.execute("SELECT * FROM sessions").fetchall()
    assert len(sessions) == 1
    s = sessions[0]
    assert s["status"] == "open" and s["purpose"] is None
    assert s["project"] == os.getcwd()
    evs = _events(conn)
    assert len(evs) == 1
    e = evs[0]
    assert e["kind"] == "deposit" and e["op"] == "import" and e["source"] == "agent"
    assert e["asset_id"] == res["items"][0]["asset_id"]
    detail = json.loads(e["detail"])
    assert detail["dest"] == res["items"][0]["dest"]
    assert detail["src"] == src
    assert "gift" in detail["tags"]


def test_deposit_hook_skips_dedupe_and_dry_run(env, tmp_path):
    """already_present is a dedupe hit, not an acquisition; dry-run is a
    plan — neither journals."""
    conn = env.conn
    src = _new_file(tmp_path, "d.md", "dry\n")
    res = imp_mod.import_paths(conn, [src], root="corpus", to="d",
                               dry_run=True)
    assert res["would_import"] == 1
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    assert _events(conn) == []
    # now the real import, then a re-import of the same bytes
    res = imp_mod.import_paths(conn, [src], root="corpus", to="d")
    assert res["imported"] == 1
    again = tmp_path / "again"
    again.mkdir()
    src2 = _new_file(again, "d2.md", "dry\n")
    res2 = imp_mod.import_paths(conn, [src2], root="corpus", to="d")
    assert res2["already_present"] == 1
    assert len(_events(conn)) == 1  # only the first import journaled


def test_extract_hook(env, tmp_path):
    conn = env.conn
    aid = env.asset_at("a.png")
    out = str(tmp_path / "out")
    res = imp_mod.checkout_paths(conn, [str(aid)], to=out)
    assert res["checkout"] == 1
    evs = _events(conn)
    assert len(evs) == 1
    assert evs[0]["kind"] == "extract" and evs[0]["op"] == "checkout"
    assert evs[0]["asset_id"] == aid
    detail = json.loads(evs[0]["detail"])
    assert detail["to"] == out and detail["link"] == "copy"


def test_read_hook_active_only(env):
    """get/preview journal only when a session is already active — a bare
    get records nothing (no implicit open, no noise)."""
    conn = env.conn
    aid = env.asset_at("a.png")
    search_mod.asset_bundle(conn, str(aid))
    assert _events(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    sess_mod.open_session(conn, project="p")
    search_mod.asset_bundle(conn, str(aid))
    evs = _events(conn)
    assert len(evs) == 1
    assert evs[0]["kind"] == "read" and evs[0]["op"] == "get"
    assert json.loads(evs[0]["detail"])["ref"] == str(aid)


# ------------------------------------------------------------------ resolution

def test_resolution_order(env, monkeypatch):
    conn = env.conn
    a = sess_mod.open_session(conn, project="a")
    b = sess_mod.open_session(conn, project="b")
    # newest open wins by default
    sess_mod.record_event(conn, "note", purpose_note="x")
    assert _events(conn)[-1]["session_id"] == b["session_id"]
    # AE_SESSION beats newest-open
    monkeypatch.setenv("AE_SESSION", a["session_uid"])
    sess_mod.record_event(conn, "note", purpose_note="y")
    assert _events(conn)[-1]["session_id"] == a["session_id"]
    # an explicit session beats the env
    sess_mod.record_event(conn, "note", purpose_note="z",
                          session=b["session_uid"])
    assert _events(conn)[-1]["session_id"] == b["session_id"]


def test_close_and_reopen(env):
    conn = env.conn
    a = sess_mod.open_session(conn, project="a")
    sess_mod.close_session(conn, a["session_uid"])
    row = conn.execute("SELECT * FROM sessions WHERE session_id=?",
                       (a["session_id"],)).fetchone()
    assert row["status"] == "closed" and row["closed_at"]
    sess_mod.close_session(conn, a["session_uid"])  # idempotent
    assert sess_mod.resolve(conn) is None  # nothing open, no env
    # a note after close implicitly opens a fresh session
    sess_mod.note_session(conn, None, "after close")
    c = sess_mod.resolve(conn)
    assert c is not None and c["project"] == os.getcwd()
    assert len(_events(conn, c["session_id"])) == 1


# ------------------------------------------------------------------ verbs + gaps

def test_note_annotate_gaps(env, tmp_path):
    conn = env.conn
    src = _new_file(tmp_path, "g.md", "g\n")
    imp_mod.import_paths(conn, [src], root="corpus", to="g")
    g = sess_mod.gaps(conn)
    assert len(g["sessions"]) == 1
    assert g["events_without_purpose"] == 1  # the deposit
    sess_mod.note_session(conn, None, "re-rendered the light version")
    sess_mod.annotate_session(conn, None, purpose="the rose-window chapter")
    g2 = sess_mod.gaps(conn)
    assert g2["sessions"] == []  # purpose filled
    # R21 P0-3: annotate backfills — the event-level gap closes with the
    # session's (the old assertion pinned "unrepairable" as the contract)
    assert g2["events_without_purpose"] == 0
    data = sess_mod.show(conn, None)
    kinds = [e["kind"] for e in data["events"]]
    # note_session adds one event; annotate(purpose=…) only fills the
    # session field — no event of its own
    assert kinds == ["deposit", "note"]


def test_show_and_assets(env, tmp_path):
    conn = env.conn
    s = sess_mod.open_session(conn, project="proj", purpose="the chapter")
    src = _new_file(tmp_path, "s.md", "s\n")
    imp_mod.import_paths(conn, [src], root="corpus", to="s",
                         tags=["plate"])
    data = sess_mod.show(conn, s["session_uid"])
    assert data["session"]["purpose"] == "the chapter"
    assert data["session"]["deposit"] == 1
    kinds = [e["kind"] for e in data["events"]]
    assert kinds == ["deposit"]
    assert data["events"][0]["asset"].endswith(".md")
    assert data["events"][0]["tags"] == ["plate"]
    a = sess_mod.session_assets(conn, s["session_uid"])
    assert len(a["assets"]) == 1
    assert a["assets"][0]["deposited"] is True
    assert a["assets"][0]["extracted"] is False
    assert a["assets"][0]["tags_snapshot"] == ["plate"]


def test_touched(env, tmp_path):
    conn = env.conn
    src = _new_file(tmp_path, "t.md", "t\n")
    res = imp_mod.import_paths(conn, [src], root="corpus", to="t")
    aid = res["items"][0]["asset_id"]
    data = sess_mod.touched(conn, str(aid))
    assert data["asset_id"] == aid
    assert len(data["events"]) == 1
    e = data["events"][0]
    assert e["kind"] == "deposit" and e["session_uid"]
    # by path ref too
    data2 = sess_mod.touched(conn, res["items"][0]["dest"])
    assert data2["asset_id"] == aid


def test_uid_shape():
    uids = [sess_mod.new_uid() for _ in range(20)]
    assert len(set(uids)) == 20
    assert all(len(u) == 13 for u in uids)
    alphabet = set(sess_mod._ALPHABET)
    assert all(set(u) <= alphabet for u in uids)


# ------------------------------------------------------------------ CLI + MCP

def test_cli_session_flow(env, tmp_path, capsys):
    conn = env.conn
    dbp = str(env.tmp_path / "assets.db")
    assert cli_mod.main(["session", "open", "--project", "proj",
                         "--purpose", "p", "--json", "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["purpose"] == "p" and out["status"] == "open"
    uid = out["session_uid"]
    assert cli_mod.main(["session", "note", uid, "a", "note",
                         "--json", "--db", dbp]) == 0
    capsys.readouterr()
    assert cli_mod.main(["session", "annotate", uid, "--note", "extra",
                         "--json", "--db", dbp]) == 0
    capsys.readouterr()
    assert cli_mod.main(["session", "close", uid, "--json", "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "closed" and out["closed_at"]
    assert cli_mod.main(["session", "list", "--json", "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["sessions"][0]["session_uid"] == uid
    assert out["sessions"][0]["note"] == 2
    assert cli_mod.main(["session", "show", uid, "--json", "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [e["kind"] for e in out["events"]] == ["note", "note"]
    assert cli_mod.main(["session", "gaps", "--json", "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["sessions"] == []  # purpose was set at open


def test_cli_session_note_ambiguous(env, tmp_path, capsys):
    """`note <text...>` with no resolvable first token is all text; a
    resolvable first token splits ref/text."""
    conn = env.conn
    dbp = str(env.tmp_path / "assets.db")
    assert cli_mod.main(["session", "open", "--json", "--db", dbp]) == 0
    uid = json.loads(capsys.readouterr().out)["session_uid"]
    assert cli_mod.main(["session", "note", "re-rendered", "the", "light",
                         "version", "--json", "--db", dbp]) == 0
    assert cli_mod.main(["session", "note", uid, "targeted", "--json",
                         "--db", dbp]) == 0
    data = sess_mod.show(conn, uid)
    texts = [e["purpose_note"] for e in data["events"]]
    assert texts == ["re-rendered the light version", "targeted"]


def test_mcp_session(env):
    conn = env.conn
    s = mcp_mod._tool_session(conn, {"action": "open", "project": "m",
                                     "purpose": "mp"})
    assert s["status"] == "open" and s["project"] == "m"
    mcp_mod._tool_session(conn, {"action": "note", "session": s["session_uid"],
                                 "text": "n"})
    data = mcp_mod._tool_session(conn, {"action": "show",
                                        "session": s["session_uid"]})
    assert [e["kind"] for e in data["events"]] == ["note"]
    a = mcp_mod._tool_session(conn, {"action": "assets",
                                     "session": s["session_uid"]})
    assert a["assets"] == []
    g = mcp_mod._tool_session(conn, {"action": "gaps"})
    assert g["sessions"] == []  # purpose set at open
    ls = mcp_mod._tool_session(conn, {"action": "list", "status": "open"})
    assert len(ls["sessions"]) == 1
    mcp_mod._tool_session(conn, {"action": "close",
                                 "session": s["session_uid"]})
    ls2 = mcp_mod._tool_session(conn, {"action": "list", "status": "open"})
    assert ls2["sessions"] == []


def test_doctor_reports_journal(env, tmp_path, capsys):
    conn = env.conn
    dbp = str(env.tmp_path / "assets.db")
    sess_mod.open_session(conn, project="doc")
    assert cli_mod.main(["doctor", "--json", "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["session"]["sessions"] == 1
    assert out["session"]["open"] == 1
    assert out["session"]["active"]  # the newest open uid
    assert out["session"]["events"] == 0
# ---------------------------------------------------------------------- P2

def test_find(env):
    """LIKE over the purpose side: sessions.purpose or event
    purpose_note; note_matches counts the event-side hits."""
    conn = env.conn
    sess_mod.open_session(conn, project="/w/chapter",
                          purpose="the rose-window chapter")
    sess_mod.note_session(conn, None, "re-rendered plate-11.7 light")
    sess_mod.close_session(conn, None)
    sess_mod.open_session(conn, project="/w/other")   # no purpose at all
    sess_mod.note_session(conn, None, "nothing special")
    hits = sess_mod.find(conn, "rose-window")
    assert len(hits) == 1
    assert hits[0]["purpose"] == "the rose-window chapter"
    assert hits[0]["note_matches"] == 0          # purpose-side hit only
    hits = sess_mod.find(conn, "plate-11.7")
    assert len(hits) == 1 and hits[0]["note_matches"] == 1
    assert sess_mod.find(conn, "nothing")[0]["purpose"] is None
    assert sess_mod.find(conn, "zzz-no-such-text") == []


def test_find_cli_and_mcp(env, capsys):
    conn = env.conn
    dbp = str(env.tmp_path / "assets.db")
    assert cli_mod.main(["session", "open", "--purpose", "medieval chapter",
                         "--json", "--db", dbp]) == 0
    capsys.readouterr()
    assert cli_mod.main(["session", "find", "medieval", "--json", "--db",
                         dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["matches"]) == 1
    assert cli_mod.main(["session", "find", "nomatch", "--db", dbp]) == 0
    assert "0 session(s)" in capsys.readouterr().out
    r = mcp_mod._tool_session(conn, {"action": "find", "text": "medieval"})
    assert len(r["matches"]) == 1


def test_relate_mid_session(env, capsys):
    """P2: a relate made while a session is active is stamped
    source='session' (SOURCE_RANK) and journaled note/relate carrying the
    session identity; without a session it stays manual and silent."""
    conn = env.conn
    dbp = str(env.tmp_path / "assets.db")
    a = env.asset_at("book/fig/fig01.png")
    b = env.asset_at("book/fig/scan01.png")
    # bare relate first: manual, no event, session None
    assert cli_mod.main(["relate", str(a), str(b), "variant-of",
                         "--json", "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["session"] is None and out["changed"] is True
    row = conn.execute("SELECT source FROM relations WHERE src_id=? "
                       "AND dst_id=? AND type='variant-of'",
                       (a, b)).fetchone()
    assert row["source"] == "manual"
    assert _events(conn) == []
    # mid-session: the same pair upgrades to source='session' (rank 4 > 3)
    s = sess_mod.open_session(conn, purpose="variant study")
    assert cli_mod.main(["relate", str(a), str(b), "variant-of",
                         "--note", "same window, light pass", "--json",
                         "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["session"] == s["session_uid"] and out["changed"] is True
    row = conn.execute("SELECT source, note FROM relations WHERE src_id=? "
                       "AND dst_id=? AND type='variant-of'",
                       (a, b)).fetchone()
    assert row["source"] == "session"
    assert row["note"] == "same window, light pass"
    evs = _events(conn)
    assert len(evs) == 1
    e = evs[0]
    assert e["kind"] == "note" and e["op"] == "relate"
    assert e["purpose_note"] == "same window, light pass"
    assert json.loads(e["detail"]) == {"src": a, "dst": b,
                                       "type": "variant-of"}
    # the MCP path mirrors it
    c = env.asset_at("book/fig/media/videos/Scene/1080p60/Scene.mp4")
    r = mcp_mod._tool_relate(conn, {"src": a, "dst": c, "type": "source-of"})
    assert r["session"] == s["session_uid"]
    assert conn.execute("SELECT source FROM relations WHERE src_id=? "
                        "AND dst_id=? AND type='source-of'",
                        (a, c)).fetchone()["source"] == "session"
    assert len(_events(conn)) == 2

# ------------------------------------------------- R21: strict refs, guards, gaps

def test_strict_session_ref(env):
    """R21 P0-1: an explicit ref that does not resolve is an ERROR —
    `close 999` used to fall through to the active session and seal
    provenance on the wrong boundary, exit 0 and all."""
    conn = env.conn
    s = sess_mod.open_session(conn, project="/w/one", purpose="first")
    assert sess_mod.close_session(conn, "999") is None
    assert sess_mod.show(conn, "999") is None
    assert sess_mod.session_assets(conn, "zz-bogus-uid") is None
    # the active session survived untouched
    assert sess_mod.resolve(conn)["session_id"] == s["session_id"]
    assert sess_mod.resolve(conn)["status"] == "open"
    # resolve_or_open with a bogus explicit ref errors instead of opening
    with pytest.raises(ValueError, match="no such session"):
        sess_mod.resolve_or_open(conn, "999")


def test_strict_ref_cli(env, capsys):
    dbp = str(env.tmp_path / "assets.db")
    assert cli_mod.main(["session", "open", "--project", "/w/cli",
                         "--purpose", "p", "--json", "--db", dbp]) == 0
    uid = json.loads(capsys.readouterr().out)["session_uid"]
    # R22 N7: session-side errors follow main()'s exit-2 convention
    assert cli_mod.main(["session", "close", "999", "--json",
                         "--db", dbp]) == 2
    assert cli_mod.main(["session", "show", "999", "--json",
                         "--db", dbp]) == 2
    assert cli_mod.main(["session", "annotate", "999", "--purpose", "WRONG",
                         "--json", "--db", dbp]) == 2
    # the real session is still open and unannotated
    data = sess_mod.show(env.conn, uid)
    assert data["session"]["status"] == "open"
    assert data["session"]["purpose"] == "p"


def test_duplicate_open_guard(env):
    """R21 P0-2: a second open for a project with one open is a forgotten
    close — guard it; --allow-multiple is the parallel-agent escape."""
    conn = env.conn
    s1 = sess_mod.open_session(conn, project="/w/proj", purpose="first")
    with pytest.raises(ValueError, match="already open"):
        sess_mod.open_session(conn, project="/w/proj")
    with pytest.raises(ValueError, match="already open"):
        sess_mod.open_session(conn, project="/w/proj/")  # normpath-equal
    s2 = sess_mod.open_session(conn, project="/w/proj",
                               allow_multiple=True)
    assert s2["session_id"] != s1["session_id"]
    sess_mod.open_session(conn, project="/w/other")   # no guard across projects


def test_import_session_flag(env, tmp_path):
    """R21 P0-2: --session pins the journal target — parallel agents
    disambiguate without racing the newest-open fallback."""
    conn = env.conn
    s1 = sess_mod.open_session(conn, project="/w/a", purpose="slot one")
    s2 = sess_mod.open_session(conn, project="/w/a", purpose="slot two",
                               allow_multiple=True)
    src = _new_file(tmp_path, "pin.md", "pinned\n")
    imp_mod.import_paths(conn, [src], root="corpus", to="pin",
                         session=s1["session_uid"])
    dep = [e for e in _events(conn) if e["kind"] == "deposit"]
    assert len(dep) == 1
    assert dep[0]["session_id"] == s1["session_id"]   # not s2 (newest)
    # R21 P0-3: the session's purpose inherits (marked)
    assert dep[0]["purpose_note"] == "slot one"
    assert json.loads(dep[0]["detail"])["purpose_inherited"] is True


def test_gaps_event_detail_and_repair(env, tmp_path):
    """R21 P0-3: gaps lists the EVENTS (with the repair command), and
    annotate --event closes one."""
    conn = env.conn
    src = _new_file(tmp_path, "gap.md", "g\n")
    imp_mod.import_paths(conn, [src], root="corpus", to="gap")
    g = sess_mod.gaps(conn)
    assert g["events_without_purpose"] == 1
    ev = g["events"][0]
    assert ev["kind"] == "deposit" and ev["op"] == "import"
    assert ev.get("asset") and ev["session_uid"]
    sess_mod.annotate_event(conn, ev["event_id"], "the seal plate slot")
    assert sess_mod.gaps(conn)["events_without_purpose"] == 0
    with pytest.raises(ValueError, match="no such event"):
        sess_mod.annotate_event(conn, 99999, "x")


def test_purpose_inheritance(env, tmp_path):
    """R21 P0-3: a deposit without --purpose inherits the session's,
    marked purpose_inherited — one forgotten flag no longer opens a
    permanent gap."""
    conn = env.conn
    sess_mod.open_session(conn, project="/w/h", purpose="chapter build")
    src = _new_file(tmp_path, "inh.md", "i\n")
    imp_mod.import_paths(conn, [src], root="corpus", to="inh")
    ev = _events(conn)[0]
    assert ev["purpose_note"] == "chapter build"
    assert json.loads(ev["detail"])["purpose_inherited"] is True


def test_show_hides_reads(env, tmp_path):
    """R21 P2-4: the timeline is deposits and extracts — reads hide
    unless --all."""
    conn = env.conn
    sess_mod.open_session(conn, project="/w/r")
    src = _new_file(tmp_path, "rd.md", "r\n")
    imp_mod.import_paths(conn, [src], root="corpus", to="rd")
    aid = _events(conn)[0]["asset_id"]
    assert search_mod.asset_bundle(conn, aid) is not None   # a read event
    data = sess_mod.show(conn, None)
    assert [e["kind"] for e in data["events"]] == ["deposit"]
    data_all = sess_mod.show(conn, None, include_reads=True)
    assert [e["kind"] for e in data_all["events"]] == ["deposit", "read"]
    # the counts still see the read (the header line stays honest)
    assert data["session"]["read"] == 1
