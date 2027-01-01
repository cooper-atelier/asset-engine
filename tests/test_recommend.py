"""tests/test_recommend.py — the ladder's v0 slice (decision 0011).

The contract under test: recall → R0 (RRF fusion + gated reuse) → house
render (25+none, seeded shuffle) → event (stored render, cand_order, R0
control vector) → batch-aware resolution → export. Plus the router, the
exclude grammar, the search-event hook, the MCP/CLI surfaces, and the
model path (scorer monkeypatched — the StartLux subprocess is the
measurements gate's job, not a unit test's).
"""

from __future__ import annotations

import json

import pytest

import asset_engine.recommend as rec
import asset_engine.session as sess
from asset_engine import cli as cli_mod
from asset_engine import mcp as mcp_mod
from asset_engine import service


# ------------------------------------------------------------------ helpers

def _open(env, project=None, purpose=None):
    s = sess.open_session(env.conn, project=project, purpose=purpose)
    return s


def _asset(env, rel):
    return env.asset_at(rel)


def _recommend(env, query="椭圆", **kw):
    kw.setdefault("model", "r0")
    return rec.recommend(env.conn, query, **kw)


# ------------------------------------------------------------------ R0 + render

def test_r0_fusion_orders_and_scores(env):
    out = _recommend(env, "椭圆")
    assert out["rows"], "椭圆 must recall the fixture book chapters"
    ids = [r["asset_id"] for r in out["rows"]]
    scores = [r["r0"] for r in out["rows"]]
    assert scores == sorted(scores, reverse=True), "R0 order is score order"
    assert all(s > 0 for s in scores[:2])
    assert out["model"] == "r0" and out["reason"] == "override"


def _cand_order(env, event_id):
    d = json.loads(env.conn.execute(
        "SELECT detail FROM asset_events WHERE event_id=?",
        (event_id,)).fetchone()[0])
    return [c["asset_id"] for c in d["cand_order"]]


def test_render_contract_25_plus_none_and_shuffle(env):
    # no query -> every asset is a candidate; the cap and the shuffle bind.
    # The shuffle permutes the RENDERED order (cand_order) — the response
    # rows stay in served (R0) order with letters attached
    _open(env)
    a = rec.recommend(env.conn, None, model="r0", seed=42, k=10)
    b = rec.recommend(env.conn, None, model="r0", seed=42, k=10)
    c = rec.recommend(env.conn, None, model="r0", seed=43, k=10)
    assert len(a["rows"]) <= 10
    assert _cand_order(env, a["event_id"]) == \
           _cand_order(env, b["event_id"]), "same seed, same permutation"
    assert _cand_order(env, a["event_id"]) != \
           _cand_order(env, c["event_id"]), "different seed shuffles"
    assert {x["asset_id"] for x in a["rows"]} == \
           set(_cand_order(env, a["event_id"])), "letters map back"
    # the stored render: letters A.., none takes the last seat
    e = env.conn.execute(
        "SELECT detail FROM asset_events WHERE event_id=?",
        (a["event_id"],)).fetchone()
    row = json.loads(e[0])["render"]
    opts = row["options"]
    assert opts[-1]["id"] == "Z" and opts[-1]["criterion"] == "none"
    assert len(opts) == len(a["rows"]) + 1
    assert all(o["id"] == rec.LETTERS[i] for i, o in enumerate(opts[:-1]))
    # row discipline: desc truncated, ≤6 tags
    for o in opts[:-1]:
        crit = o["criterion"].split("  ")
        assert len(crit) <= 7


def test_event_shape(env):
    s = _open(env, purpose="椭圆曲线项目")
    out = _recommend(env, "椭圆", project="proj-x")
    eid = out["event_id"]
    assert eid is not None
    e = env.conn.execute(
        "SELECT kind, op, asset_id, detail, purpose_note FROM asset_events "
        "WHERE event_id=?", (eid,)).fetchone()
    assert e["kind"] == "recommend" and e["op"] == "rules"
    assert e["asset_id"] is None, "the event is about the whole set"
    assert e["purpose_note"] == "椭圆", "resolution joins on the query"
    d = json.loads(e["detail"])
    for key in ("query", "filters", "k", "candidates", "cand_order", "seed",
                "scores", "scores_r0", "excluded", "profile_src",
                "project_events_at_call", "render_ver", "profile_ver",
                "model", "route_reason", "render", "render_hash"):
        assert key in d, f"detail missing {key}"
    assert d["scores"] is None, "r0-only: the challenger vector is null"
    assert d["scores_r0"] and len(d["scores_r0"]) == len(d["candidates"])
    assert d["render_hash"] == rec.render_hash(d["render"])
    sess.close_session(env.conn, s["session_uid"])


def test_no_session_no_event(env):
    # no session open -> ranking serves, nothing journaled
    out = _recommend(env, "椭圆")
    assert out["event_id"] is None
    assert any("no open session" in h for h in out["hints"])


# ------------------------------------------------------------------ resolution

def test_resolution_batch_accepted(env):
    s = _open(env)
    out = _recommend(env, "椭圆")
    cands = [r["asset_id"] for r in out["rows"]]
    # batch: BOTH candidates accepted (moments average 7.4, not one pick)
    for aid in cands:
        sess.record_event(env.conn, "extract", asset_id=aid)
    sess.close_session(env.conn, s["session_uid"])
    e = next(x for x in rec._recommend_events(env.conn)
             if x["event_id"] == out["event_id"])
    st = rec.resolve_recommend(env.conn, e)
    assert st["status"] == "accepted"
    assert set(st["accepted"]) == set(cands), "accepted is a SET"
    assert st["negatives"] == []


def test_resolution_superseded_and_miss(env):
    s1 = _open(env)
    r1 = _recommend(env, "椭圆")
    r2 = _recommend(env, "椭圆 曲线")     # refined before any extract
    sess.close_session(env.conn, s1["session_uid"])
    evs = {x["event_id"]: x for x in rec._recommend_events(env.conn)}
    assert rec.resolve_recommend(env.conn, evs[r1["event_id"]])["status"] \
        == "superseded"
    assert rec.resolve_recommend(env.conn, evs[r2["event_id"]])["status"] \
        == "miss", "closed session, empty window"


def test_resolution_pending(env):
    _open(env)
    out = _recommend(env, "椭圆")
    e = next(x for x in rec._recommend_events(env.conn)
             if x["event_id"] == out["event_id"])
    assert rec.resolve_recommend(env.conn, e)["status"] == "pending"


# ------------------------------------------------------------------ reuse gate

def test_reuse_gated_by_repeats(env):
    ch01 = _asset(env, "book/ch01.md")
    ch01zh = _asset(env, "book/zh/ch01_zh.md")
    # project P: ch01 extracted 6x -> 5 repeats -> the gate opens
    a = _open(env, project="P")
    for _ in range(6):
        sess.record_event(env.conn, "extract", asset_id=ch01,
                          session=a["session_uid"])
    b = _open(env, project="P2")            # the recommend's own session
    out = rec.recommend(env.conn, "椭圆", model="r0", project="P",
                        session=b["session_uid"])
    reuse = rec.reuse_stats(env.conn, "P", b["session_uid"])
    assert reuse["repeats"] == 5 and reuse["weight"] > 0
    row = next(r for r in out["rows"] if r["asset_id"] == ch01)
    assert "reuse-seat" in row["why"]
    # below the gate: a fresh project has no reuse term at all
    reuse0 = rec.reuse_stats(env.conn, "P2", b["session_uid"])
    assert reuse0["repeats"] == 0 and reuse0["weight"] == 0.0
    assert ch01zh  # both chapters recalled; only ch01 carries the seat


def test_current_session_hard_excluded(env):
    ch01 = _asset(env, "book/ch01.md")
    s = _open(env, project="P")
    sess.record_event(env.conn, "extract", asset_id=ch01,
                      session=s["session_uid"])
    out = rec.recommend(env.conn, "椭圆", model="r0", project="P",
                        session=s["session_uid"])
    assert ch01 not in [r["asset_id"] for r in out["rows"]], \
        "taken in THIS session's window never re-enters"


# ------------------------------------------------------------------ route

def test_route_no_weights(env, monkeypatch):
    monkeypatch.setattr(rec, "model_dir", lambda: None)
    rt = rec.route(env.conn)
    assert rt["model"] == "r0" and rt["reason"] == "no-weights"


def test_route_cold_project(env, monkeypatch):
    monkeypatch.setattr(rec, "model_installed", lambda: True)
    monkeypatch.setattr(rec, "model_score", lambda row, timeout=300: None)
    s = _open(env, project="cold")
    rt = rec.route(env.conn, project="cold")
    assert rt["model"] == "v0"
    assert rt["reason"].startswith("project-cold")
    out = rec.recommend(env.conn, "椭圆", model="auto",
                        session=s["session_uid"])
    assert out["model"] == "r0", "cold: R0 serves"
    assert "cold project" in " ".join(out["hints"])
    sess.close_session(env.conn, s["session_uid"])


def test_route_override(env, monkeypatch):
    monkeypatch.setattr(rec, "model_installed", lambda: True)
    rt = rec.route(env.conn, model="none")
    assert rt["model"] == "r0" and rt["reason"] == "override"


# ------------------------------------------------------------------ exclude grammar

def test_exclude_grammar(env):
    s = _open(env)
    out = _recommend(env, "椭圆", exclude=["orient=square", "tag:nocturne",
                                           "水印版", "kind=image"])
    d = json.loads(env.conn.execute(
        "SELECT detail FROM asset_events WHERE event_id=?",
        (out["event_id"],)).fetchone()[0])
    ex = d["excluded"]
    assert ex["structured"]["orient"] == "square"
    assert ex["structured"]["kind"] == "image"
    assert "tag:nocturne" in ex["structured"]["tags"]
    assert ex["free"] == ["水印版"], "no watermark tag exists — prompt-only"
    struct, free = rec.parse_excludes(["orient=square", "license=CC0",
                                       "media", "方图"])
    assert struct == {"orient": "square", "license": "CC0", "media": True}
    assert free == ["方图"]
    sess.close_session(env.conn, s["session_uid"])


# ------------------------------------------------------------------ search hook

def test_search_event_hook(env):
    s = _open(env)
    service.search_payload(env.conn, query="椭圆")
    evs = [json.loads(r[0] or "{}") | {"e": r}
           for r in env.conn.execute(
               "SELECT detail FROM asset_events WHERE kind='note' "
               "AND op='search'")]
    assert len(evs) == 1, "one search, one event"
    assert evs[0]["query"] == "椭圆"
    assert evs[0]["top_ids"], "top ids ride the event"
    # dedupe: identical (query, filters) in the session records nothing
    service.search_payload(env.conn, query="椭圆")
    n = env.conn.execute(
        "SELECT COUNT(*) FROM asset_events WHERE op='search'").fetchone()[0]
    assert n == 1
    # a refined query is a new event
    service.search_payload(env.conn, query="椭圆 曲线")
    n = env.conn.execute(
        "SELECT COUNT(*) FROM asset_events WHERE op='search'").fetchone()[0]
    assert n == 2
    sess.close_session(env.conn, s["session_uid"])
    # the hook owns its commit — the events survive a fresh connection
    # (record_event never commits; without the hook's commit the CLI's
    # close rolled every search event back)
    from asset_engine import db as dbmod
    conn2 = dbmod.connect(str(env.tmp_path / "assets.db"))
    try:
        n2 = conn2.execute(
            "SELECT COUNT(*) FROM asset_events WHERE op='search'").fetchone()[0]
        assert n2 == 2
    finally:
        conn2.close()


def test_search_event_no_session(env):
    n0 = env.conn.execute(
        "SELECT COUNT(*) FROM asset_events WHERE op='search'").fetchone()[0]
    service.search_payload(env.conn, query="椭圆")
    n1 = env.conn.execute(
        "SELECT COUNT(*) FROM asset_events WHERE op='search'").fetchone()[0]
    assert n1 == n0, "no open session -> nothing journaled"


# ------------------------------------------------------------------ export

def test_export_for_train(env):
    s = _open(env, project="P")
    out = _recommend(env, "椭圆", project="P", session=s["session_uid"])
    cands = [r["asset_id"] for r in out["rows"]]
    letter = next(r["letter"] for r in out["rows"] if r["asset_id"] == cands[0])
    sess.record_event(env.conn, "extract", asset_id=cands[0])
    sess.close_session(env.conn, s["session_uid"])
    res = rec.export_for_train(env.conn, fmt="jsonl")
    assert res["events"] == 1 and res["accepted"] == 1
    line = json.loads(res["lines"][0])
    assert line["status"] == "accepted"
    assert line["target_letters"] == [letter], "soft target over letters"
    assert abs(line["target"][letter] - 1.0) < 1e-9
    assert set(line["negatives"]) == set(
        c["letter"] for c in
        json.loads(env.conn.execute(
            "SELECT detail FROM asset_events WHERE event_id=?",
            (out["event_id"],)).fetchone()[0])["cand_order"]
        if c["asset_id"] in cands[1:])
    assert line["render_hash"], "the stored render rides the export"
    assert line["state"] and line["options"], "stored, never re-rendered"
    # the startlux interchange envelope
    res2 = rec.export_for_train(env.conn, fmt="startlux")
    line2 = json.loads(res2["lines"][0])
    assert line2["questions"]["pick"]["type"] == "choice"
    assert line2["target"] and line2["meta"]["event_id"] == out["event_id"]


# ------------------------------------------------------------------ model path

def test_model_score_reorders_and_abstains(env, monkeypatch):
    s = _open(env)
    # scorer that favors the LAST r0 row and leans none
    def fake_model_score(row, timeout=300):
        probs = {o["id"]: 0.001 for o in row["options"]}
        last = row["options"][-2]["id"]
        probs[last] = 0.997
        probs["Z"] = 0.001
        return {"pick": last, "confidence": 0.99,
                "probabilities": probs, "tokens": 1234, "ms": 5.0}
    monkeypatch.setattr(rec, "model_score", fake_model_score)
    monkeypatch.setattr(rec, "model_installed", lambda: True)
    out = rec.recommend(env.conn, "椭圆", model="v0",
                        session=s["session_uid"])
    assert out["model"] == "v0"
    # the favored letter's asset ranks first
    favored = next(r for r in out["rows"]
                   if r["p"] is not None and r["p"] > 0.9)
    assert out["rows"][0]["asset_id"] == favored["asset_id"]
    assert out["tokens"] == 1234
    row = env.conn.execute(
        "SELECT op, detail FROM asset_events WHERE event_id=?",
        (out["event_id"],)).fetchone()
    e = json.loads(row["detail"])
    assert e["scores"] and e["scores_r0"], "paired vectors recorded"
    assert e["model"] == "v0" and row["op"] == "rerank"
    sess.close_session(env.conn, s["session_uid"])


def test_model_degrades_without_path(env, monkeypatch):
    monkeypatch.setattr(rec, "model_installed", lambda: True)
    monkeypatch.setattr(rec, "model_score", lambda row, timeout=300: None)
    s = _open(env)
    out = rec.recommend(env.conn, "椭圆", model="v0",
                        session=s["session_uid"])
    assert out["model"] == "r0"
    assert "degraded" in out["reason"]
    sess.close_session(env.conn, s["session_uid"])


# ------------------------------------------------------------------ surfaces

def test_cli_recommend(env):
    rc = cli_mod.main(["recommend", "椭圆", "--model", "r0", "--json",
                       "--db", str(env.tmp_path / "assets.db")])
    assert rc == 0


def test_cli_session_export(env):
    _open(env)
    _recommend(env, "椭圆")
    rc = cli_mod.main(["session", "export", "--for-train", "--json",
                       "--db", str(env.tmp_path / "assets.db")])
    assert rc == 0
    # the intent marker is required
    rc2 = cli_mod.main(["session", "export", "--json",
                        "--db", str(env.tmp_path / "assets.db")])
    assert rc2 == 2


def test_mcp_recommend_tool(env):
    sess.open_session(env.conn)
    resp = mcp_mod.handle_message(env.conn, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "recommend",
                   "arguments": {"query": "椭圆", "model": "r0"}}})
    assert "isError" not in resp.get("result", {})
    result = json.loads(resp["result"]["content"][0]["text"])
    assert result["rows"] and result["model"] == "r0"
    # the session tool's export action
    resp2 = mcp_mod.handle_message(env.conn, {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "session",
                   "arguments": {"action": "export", "for_train": True}}})
    r2 = json.loads(resp2["result"]["content"][0]["text"])
    assert r2["events"] >= 1


def test_doctor_recommends_state(env):
    out = service.doctor_payload(env.conn)
    rs = out["recommend"]
    assert "model_dir" in rs and "route" in rs and "counts" in rs
    assert rs["render_ver"] == rec.RENDER_VER