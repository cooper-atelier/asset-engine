"""tests/test_recommend.py — the ladder's v0 slice (decision 0011).

The contract under test: recall → R0 (RRF fusion + gated reuse) → house
render (25+none, seeded shuffle) → event (stored render, cand_order, R0
control vector) → batch-aware resolution → export. Plus the router, the
exclude grammar, the search-event hook, the MCP/CLI surfaces, and the
model path (scorer monkeypatched — the scorer subprocess is the
measurements gate's job, not a unit test's).
"""

from __future__ import annotations

import json

import pytest

import asset_engine.recommend as rec
import asset_engine.session as sess
from asset_engine import cli as cli_mod
from asset_engine import db as dbmod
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


def test_criterion_scrubs_machine_paths(env):
    # round-28 review §3.4: the criterion rides into the render — which
    # is TRAINING INPUT — so a description quoting /Users/... must not
    # ship the machine path (the journal-hygiene counter found 68/200
    # sim events carrying one; RENDER_VER bumped to 2 for the scrub)
    _open(env)
    aid = env.conn.execute(
        "SELECT asset_id FROM assets LIMIT 1").fetchone()[0]
    env.conn.execute(
        "UPDATE assets SET meta=json_set(COALESCE(meta,'{}'),"
        " '$.manifest_desc', ?) WHERE asset_id=?",
        ("图版出处见 /Users/dino/Downloads/7/7.md 的扫描件", aid))
    env.conn.commit()
    out = rec.recommend(env.conn, None, model="r0", seed=42, k=25)
    e = env.conn.execute(
        "SELECT detail FROM asset_events WHERE event_id=?",
        (out["event_id"],)).fetchone()
    crits = [o["criterion"] for o in json.loads(e[0])["render"]["options"]]
    assert any("<abs>" in c for c in crits), crits
    assert not any("/Users/" in c for c in crits), crits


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
                "scores", "scores_r0", "scores_index", "arm", "coin",
                "p_max", "chance_corrected", "n_options", "excluded",
                "profile_src", "project_events_at_call", "render_ver",
                "profile_ver", "model", "route_reason", "render",
                "render_hash"):
        assert key in d, f"detail missing {key}"
    assert d["scores"] is None, "r0-only: the challenger vector is null"
    # contract: BOTH vectors live in options space — the candidates
    # plus the none slot
    assert d["scores_index"] == "options"
    assert d["scores_r0"] and \
        len(d["scores_r0"]) == len(d["candidates"]) + 1
    assert d["arm"] == "treatment"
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
    # The exclusion entry point is tag_NOT, not tags
    assert ex["structured"]["tag_not"] == ["nocturne"]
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
    # The default export is training-only — the window is still
    # open (pending), so nothing ships without --include-unresolved
    assert r2["events"] == 0
    assert r2["skipped_unresolved"] >= 1
    resp3 = mcp_mod.handle_message(env.conn, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "session",
                   "arguments": {"action": "export", "for_train": True,
                                 "include_unresolved": True}}})
    r3 = json.loads(resp3["result"]["content"][0]["text"])
    assert r3["events"] >= 1


def test_doctor_recommends_state(env):
    out = service.doctor_payload(env.conn)
    rs = out["recommend"]
    assert "model_dir" in rs and "route" in rs and "counts" in rs
    assert rs["render_ver"] == rec.RENDER_VER

# ------------------------------------------------- round-25 review: the fixes

def _detail(env, eid):
    return json.loads(env.conn.execute(
        "SELECT detail FROM asset_events WHERE event_id=?",
        (eid,)).fetchone()[0])


def _dbpath(env):
    return env.conn.execute("PRAGMA database_list").fetchone()[2]


# --- --exclude tag:X is the EXCLUSION entry point

def test_exclude_tag_not_filters(env):
    ch01 = _asset(env, "book/ch01.md")
    dbmod.add_tag(env.conn, ch01, "nocturne")
    s = _open(env)
    base = _recommend(env, "椭圆")
    assert ch01 in [r["asset_id"] for r in base["rows"]]
    out = _recommend(env, "椭圆", exclude=["tag:nocturne"])
    ids = [r["asset_id"] for r in out["rows"]]
    assert ch01 not in ids, "the excluded tag's asset is gone"
    assert ids, "the exclusion narrows, it does not empty the page"
    d = _detail(env, out["event_id"])
    assert d["excluded"]["structured"]["tag_not"] == ["nocturne"]
    assert d["filters"].get("tag_not") == ["nocturne"]
    sess.close_session(env.conn, s["session_uid"])


# --- the kernel cap is a contract (clamp + no duplicate Z)

def test_k_clamp_and_letter_cap(env):
    # 30 bare assets so the cap actually binds (the fixture has ~8)
    for i in range(30):
        env.conn.execute(
            "INSERT INTO assets(sha256, bytes, kind, ext, first_seen, "
            "last_seen) VALUES(?,?,?,?,?,?)",
            (f"fake{i:04d}", 1, "photo", "png", "2027-01-01T00:00:00Z",
             "2027-01-01T00:00:00Z"))
        aid = env.conn.execute(
            "SELECT last_insert_rowid()").fetchone()[0]
        env.conn.execute(
            "INSERT INTO locations(asset_id, path, is_primary, root_id) "
            "VALUES(?,?,1,NULL)", (aid, f"/fake/f{i}.png"))
    env.conn.commit()
    out = rec.recommend(env.conn, None, model="r0", k=30, seed=5)
    assert len(out["rows"]) == rec.MAX_CANDIDATES
    letters = [r["letter"] for r in out["rows"]]
    assert len(set(letters)) == len(letters), "no duplicate letters"
    assert "Z" not in letters, "none's seat never carries a candidate"


def test_build_row_cap_asserts(env):
    rows = [{"asset_id": i} for i in range(rec.MAX_CANDIDATES + 1)]
    profile = {"src": "empty", "project": None, "sessions": 0,
               "tags": [], "reps": [], "recent": []}
    with pytest.raises(ValueError):
        rec.build_row(env.conn, rows, None, profile, None, None, 1)


# --- the query-shape flags reach the recall (and the event)

def test_query_shape_flags_reach_recall(env):
    s = _open(env)
    q = "椭圆 曲线 不存在词"
    a = _recommend(env, q)                       # AND: no row holds all
    b = _recommend(env, q, filters={"any_": True})   # OR: the chapter returns
    assert len(a["rows"]) < len(b["rows"]), "--any changes the page"
    da = _detail(env, b["event_id"])
    assert da["filters"].get("any_") is True
    c = _recommend(env, "椭圆", filters={"expand": True})
    dc = _detail(env, c["event_id"])
    assert dc["filters"].get("expand") is True
    sess.close_session(env.conn, s["session_uid"])


# --- the LIKE tier enters RRF (control vector not all-zero)

def test_like_tier_r0_not_degenerate(env):
    # "h01" is a path SUBSTRING, not a token: FTS misses, the LIKE tier
    # carries it (score None, why ['path','like'] — the shape the old
    # `score is not None` tier test never saw)
    out = rec.recommend(env.conn, "h01", model="r0")
    rows = out["rows"]
    assert rows, "the LIKE tier must recall the zh chapter"
    assert any(r["r0"] > 0 for r in rows), "LIKE rows enter RRF"
    assert any("like" in (r.get("why") or []) for r in rows)


# --- the count cache invalidates on session close

def test_counts_invalidate_on_close(env):
    s = _open(env)
    _recommend(env, "椭圆")                       # pending window
    c1 = rec.recommend_counts(env.conn)
    assert c1["resolved"] == 0
    sess.close_session(env.conn, s["session_uid"])
    c2 = rec.recommend_counts(env.conn)
    assert c2["miss"] == 1 and c2["resolved"] == 1, \
        "close is an UPDATE on sessions — the fingerprint must catch it"


# --- the counts fold the render gate + per-project accepted

def test_counts_fold_project_and_render(env):
    s = _open(env, project="P-fold")
    out = _recommend(env, "椭圆", project="P-fold",
                     session=s["session_uid"])
    sess.record_event(env.conn, "extract",
                      asset_id=out["rows"][0]["asset_id"],
                      session=s["session_uid"])
    c = rec.recommend_counts(env.conn)
    assert c["v1_render_ok"] is True
    assert c["by_project_accepted"].get("P-fold") == 1
    assert rec.project_accepted(env.conn, "P-fold") == 1


# --- the ε-coin arm, the options-space contract,
#     and the chance-corrected confidence (fake model, flipped seed)

def _fake_probs(row, top="A", top_p=0.6):
    n = len(row["options"])
    probs = {o["id"]: (0.5 / max(1, n - 2)) for o in row["options"]}
    probs[top] = top_p
    return probs


def test_epsilon_coin_control_arm(env, monkeypatch):
    seed = next(s for s in range(200000)
                if rec.control_coin(s) < rec.CONTROL_EPS)
    monkeypatch.setattr(rec, "model_installed", lambda: True)
    monkeypatch.setattr(rec, "model_score",
                        lambda row, timeout=300: {
                            "pick": "A", "confidence": 0.6,
                            "probabilities": _fake_probs(row),
                            "tokens": 10, "ms": 1.0})
    s = _open(env, project="P-ctrl")
    for _ in range(3):        # pe >= COLD_START_EVENTS -> not cold
        sess.record_event(env.conn, "note", session=s["session_uid"])
    out = rec.recommend(env.conn, "椭圆", model="auto", seed=seed,
                        project="P-ctrl", session=s["session_uid"])
    assert out["arm"] == "control"
    assert out["model"] == "r0", "R0 serves on the coin"
    assert any("ε-coin control" in h for h in out["hints"])
    d = _detail(env, out["event_id"])
    assert d["arm"] == "control" and d["coin"] < rec.CONTROL_EPS
    assert d["scores"] is not None and d["scores_r0"] is not None, \
        "the paired shadow decision is recorded"
    # options space: both vectors the same length, the none slot included
    assert len(d["scores"]) == len(d["scores_r0"]) \
        == len(d["render"]["options"])
    assert d["scores_index"] == "options"
    # the control arm keeps R0's served order (same seed -> same order)
    ref = rec.recommend(env.conn, "椭圆", model="r0", seed=seed,
                        project="P-ctrl", session=s["session_uid"])
    assert [r["asset_id"] for r in out["rows"]] == \
           [r["asset_id"] for r in ref["rows"]]


def test_chance_corrected_confidence(env, monkeypatch):
    monkeypatch.setattr(rec, "model_installed", lambda: True)
    monkeypatch.setattr(rec, "model_score",
                        lambda row, timeout=300: {
                            "pick": "A", "confidence": 0.6,
                            "probabilities": _fake_probs(row),
                            "tokens": 5, "ms": 1.0})
    s = _open(env, project="P-cc")
    for _ in range(3):
        sess.record_event(env.conn, "note", session=s["session_uid"])
    out = rec.recommend(env.conn, "椭圆", model="auto",
                        project="P-cc", session=s["session_uid"])
    d = _detail(env, out["event_id"])
    n = d["n_options"]
    assert out["p_max"] == d["p_max"] == 0.6
    expected = (0.6 - 1.0 / n) / (1.0 - 1.0 / n)
    assert abs(out["chance_corrected"] - expected) < 1e-4
    assert abs(d["chance_corrected"] - expected) < 1e-4


# --- export hygiene (accepted-only default, cap, unresolved flag)

def test_export_hygiene(env):
    sa = _open(env)
    r1 = _recommend(env, "椭圆")
    sess.record_event(env.conn, "extract",
                      asset_id=r1["rows"][0]["asset_id"],
                      session=sa["session_uid"])
    # the same query: r1's extract is hard-excluded from r2's recall (the
    # current session's window), so r2 lands on the OTHER chapter
    r2 = _recommend(env, "椭圆")
    sess.record_event(env.conn, "extract",
                      asset_id=r2["rows"][0]["asset_id"],
                      session=sa["session_uid"])
    sess.close_session(env.conn, sa["session_uid"])
    sb = _open(env)
    _recommend(env, "椭圆")                       # closed, no extract -> miss
    sess.close_session(env.conn, sb["session_uid"])
    data = rec.export_for_train(env.conn)
    assert data["events"] == 2, "accepted-only by default"
    assert data["skipped_unresolved"] == 1
    assert data["scores_index"] == "options"
    data2 = rec.export_for_train(env.conn, include_unresolved=True)
    assert data2["events"] == 3
    data3 = rec.export_for_train(env.conn, session_cap=1)
    assert data3["events"] == 1, "the cap keeps the newest per session"
    assert data3["skipped_unresolved"] == 1


# --- session show carries the resolution

def test_show_resolution(env):
    s = _open(env)
    r = _recommend(env, "椭圆")
    aid = r["rows"][0]["asset_id"]
    sess.record_event(env.conn, "extract", asset_id=aid,
                      session=s["session_uid"])
    data = sess.show(env.conn, s["session_uid"])
    ev = next(e for e in data["events"] if e["kind"] == "recommend")
    res = ev["resolution"]
    assert res["status"] == "accepted"
    assert res["accepted"] == [aid]
    assert res["negatives"] == len(ev["detail"]["candidates"]) - 1


# --- search-event purity + whole-session dedupe

def test_search_event_purity_and_dedupe(env):
    s = _open(env)
    rec.record_search_event(env.conn, "椭圆",
                            {"diverse_threshold": 5, "media": True}, [1, 2])
    rec.record_search_event(env.conn, "椭圆", {"diverse_threshold": 8}, [1])
    rows = env.conn.execute(
        """SELECT detail FROM asset_events
            WHERE kind='note' AND op='search' ORDER BY event_id""").fetchall()
    d0 = json.loads(rows[0][0])
    d1 = json.loads(rows[1][0])
    assert d0["filters"] == {"media": True}, "the default threshold is noise"
    assert d1["filters"] == {"diverse_threshold": 8}, "a non-default rides"
    # whole-session dedupe: 25 distinct queries, then the first again
    for i in range(25):
        rec.record_search_event(env.conn, f"q{i}", {}, [1])
    rec.record_search_event(env.conn, "q0", {}, [1])
    n = env.conn.execute(
        """SELECT COUNT(*) FROM asset_events
            WHERE kind='note' AND op='search'""").fetchone()[0]
    assert n == 27, "q0 dedupes against the whole session, not 20 events"


# --- the model source is visible

def test_model_source(env, monkeypatch, tmp_path):
    monkeypatch.setenv("AE_MODEL_DIR", str(tmp_path))
    assert rec.model_source() == "env AE_MODEL_DIR"
    monkeypatch.delenv("AE_MODEL_DIR")
    assert rec.model_source() in (None, f"repo {rec.MODEL_SUBDIR}",
                                  "default (machine path)")


# --- the --query alias + the MCP filters object

def test_recommend_query_alias(env):
    dbp = _dbpath(env)
    sess.open_session(env.conn)
    assert cli_mod.main(["recommend", "--query", "椭圆", "--model", "r0",
                         "--db", dbp]) == 0
    assert cli_mod.main(["recommend", "椭圆", "--model", "r0",
                         "--db", dbp]) == 0


def test_mcp_recommend_filters_object(env):
    ch01 = _asset(env, "book/ch01.md")
    dbmod.add_tag(env.conn, ch01, "nocturne")
    sess.open_session(env.conn)
    resp = mcp_mod.handle_message(env.conn, {
        "jsonrpc": "2.0", "id": 9, "method": "tools/call",
        "params": {"name": "recommend",
                   "arguments": {"query": "椭圆", "model": "r0",
                                 "filters": {"tags": ["nocturne"]}}}})
    result = json.loads(resp["result"]["content"][0]["text"])
    assert result["rows"]
    assert all(r["asset_id"] == ch01 for r in result["rows"])
    d = _detail(env, result["event_id"])
    assert d["filters"]["tags"] == ["nocturne"]


# --- the implicit attach warns when it crosses projects

def test_cross_project_attach_warning(env):
    s = _open(env, project="/tmp/some-other-project")
    out = rec.recommend(env.conn, "椭圆")      # no session, no project
    assert out["project"] == "/tmp/some-other-project"
    assert any("attached to open session" in h for h in out["hints"])
    d = _detail(env, out["event_id"])
    assert "attach_warning" in d
    # the explicit ref overrides
    out2 = rec.recommend(env.conn, "椭圆", session=s["session_uid"])
    assert not any("attached" in h for h in out2["hints"])


# --- the browse layer: sheet / preview / scan events

def test_view_events_and_dedupe(env):
    s = _open(env)
    rec.record_view_event(env.conn, "sheet",
                          {"query": "椭圆", "filters": {"media": True},
                           "cells": 4})
    rec.record_view_event(env.conn, "sheet",
                          {"query": "椭圆", "filters": {"media": True},
                           "cells": 4})          # deduped
    rec.record_view_event(env.conn, "preview",
                          {"ref": "32", "asset_id": 32})
    rec.record_view_event(env.conn, "scan", {"roots": None, "new": 3})
    ops = [r[0] for r in env.conn.execute(
        "SELECT op FROM asset_events WHERE kind='note'")]
    assert ops.count("sheet") == 1 and ops.count("preview") == 1
    assert ops.count("scan") == 1
    # no session -> no event
    sess.close_session(env.conn, s["session_uid"])
    assert rec.record_view_event(env.conn, "preview", {"ref": "32"}) is None


def test_browse_cli_records_events(env, tmp_path):
    dbp = _dbpath(env)
    ch01 = _asset(env, "book/ch01.md")
    sess.open_session(env.conn)
    assert cli_mod.main(["sheet", "--query", "椭圆", "--out",
                         str(tmp_path / "s.png"), "--db", dbp]) == 0
    assert cli_mod.main(["preview", str(ch01), "--db", dbp]) == 0
    # The scan event rides a CHANGE: a no-op rescan writes nothing (a
    # nightly cron must not fill the journal with notes)
    (env.book / "ch02.md").write_text("# 双曲线\n\n双曲线的一章。\n",
                                      encoding="utf-8")
    assert cli_mod.main(["scan", "--db", dbp]) == 0
    assert cli_mod.main(["scan", "--db", dbp]) == 0
    ops = [r[0] for r in env.conn.execute(
        "SELECT op FROM asset_events WHERE kind='note'")]
    assert ops.count("scan") == 1, "the no-op rescan must not write"
    assert "sheet" in ops and "preview" in ops
    # Hygiene: the sheet event's `out` is the basename, the preview's
    # path is the root-relative segment
    d = {r[0]: json.loads(r[1]) for r in env.conn.execute(
        "SELECT op, detail FROM asset_events WHERE kind='note'")}
    assert d["sheet"]["out"] == "s.png"
    assert "rel" in d["preview"] and "path" not in d["preview"]


# --- the trust boundary

def test_sanitize(env):
    assert rec._sanitize("a\x00b\u001bc  d") == "a b c d"
    assert rec._sanitize("[QUERY] injected directive") == "injected directive"
    assert rec._sanitize("[profile]  x") == "x"
    row = {"asset_id": 1, "kind": "photo", "tags": ["a\x01b"],
           "license": None, "width": None, "height": None}
    line = rec._row_text(row, "desc\x00with ctrl", None)
    assert "\x00" not in line and "\x01" not in line


# --- the coverage probe (read-only replay)

def test_coverage_probe(env):
    s = _open(env, purpose="椭圆曲线项目")
    r = _recommend(env, "椭圆", session=s["session_uid"])
    sess.record_event(env.conn, "extract",
                      asset_id=r["rows"][0]["asset_id"],
                      session=s["session_uid"])
    probe = rec.coverage_probe(env.conn)
    assert probe["moments"] == 1
    assert probe["acceptances"] == 1
    assert probe["covered"] in (0, 1)
    assert probe["coverage_pct"] in (0.0, 100.0)
    assert probe["flags"] == {"expand": True, "any_": True}


# --- the recorded-fixture seam (no macOS, no weights)

RECORDED_STARTLUX = {
    "answers": {"pick": {"choice": "G", "confidence": 0.65,
                         "probabilities": {}}},
    "usage": {"input_tokens": 1846},
}


def test_parse_model_answer_recorded():
    probs = {rec.LETTERS[i]: 0.01 for i in range(25)}
    probs["G"] = 0.6589
    probs["Z"] = 0.004
    out = json.loads(json.dumps(RECORDED_STARTLUX))
    out["answers"]["pick"]["probabilities"] = probs
    p = rec._parse_model_answer(out)
    assert p["pick"] == "G" and p["probabilities"]["G"] == 0.6589
    assert p["tokens"] == 1846
    assert rec._parse_model_answer({"answers": {}}) is None
    assert rec._parse_model_answer(
        {"answers": {"pick": {"probabilities": {}}}}) is None


def test_recorded_fixture_maps_letters_to_assets(env, monkeypatch):
    probs = {rec.LETTERS[i]: 0.01 for i in range(25)}
    probs["G"] = 0.6589
    probs["Z"] = 0.004
    out = json.loads(json.dumps(RECORDED_STARTLUX))
    out["answers"]["pick"]["probabilities"] = probs
    parsed = rec._parse_model_answer(out)
    monkeypatch.setattr(rec, "model_installed", lambda: True)
    monkeypatch.setattr(rec, "model_score",
                        lambda row, timeout=300: {**parsed, "ms": 1.0})
    s = _open(env)
    # query None -> every asset is a candidate, so all 26 letters exist
    # and the recorded G really has a seat
    res = rec.recommend(env.conn, None, model="v0", seed=7, k=25,
                        session=s["session_uid"])
    row_g = next(r for r in res["rows"] if r["letter"] == "G")
    assert res["rows"][0]["asset_id"] == row_g["asset_id"], \
        "the model's top letter serves first"
    assert row_g["p"] == 0.6589
    d = _detail(env, res["event_id"])
    assert len(d["scores"]) == len(d["render"]["options"])
    assert d["scores_index"] == "options"
    assert d["tokens"] == 1846

# --- the contract's new fields, quotas, hygiene, retention

def test_event_contract_fields(env):
    """readout_ver / letter_ids_hash / model_temp / path_mix / experiment
    ride every recommend event — calibration stratifies on readout_ver and
    the letter hash (the same letters must mean the same probabilities)."""
    s = _open(env)
    out = _recommend(env, session=s["session_uid"])
    d = _detail(env, out["event_id"])
    assert d["readout_ver"] == rec.READOUT_VER
    assert d["letter_ids_hash"] == rec.letter_ids_hash()
    assert d["model_temp"] is None or isinstance(d["model_temp"], float)
    assert set(d["path_mix"]) == set(rec.QUOTA)
    # model="r0" overrides — the coin does not fire on an r0 override
    assert d["experiment"] == {"coin": 0.0, "interleave": False}
    assert out["abstain_raw"] is False and "abstain" not in out


def test_apply_quota_sinks_full_tiers():
    """R0b: a full tier sinks below the unfull tiers' rows; path_mix
    counts the seated rows per tier (first-path-wins attribution)."""
    rows = ([{"asset_id": i, "score_parts": {"bm25_body": -1.0},
              "tags": []} for i in range(10)]
            + [{"asset_id": 100, "why": ["like"], "score_parts": None,
                "tags": []},
               {"asset_id": 101, "why": ["like"], "score_parts": None,
                "tags": []}])
    member = rec.tier_membership(rows, "q", {"tags": []}, {"taken": {}})
    assert member[0] == "fts" and member[100] == "like"
    r0 = [10 - i for i in range(10)] + [0.5, 0.4]
    order = sorted(range(len(rows)), key=lambda i: (-r0[i], i))
    new_order, mix = rec.apply_quota(order, r0, rows, member)
    assert mix == {"fts": 8, "like": 2, "vec": 0, "profile": 0, "reuse": 0}
    assert new_order[:8] == [0, 1, 2, 3, 4, 5, 6, 7]
    assert new_order[8:10] == [10, 11]     # the like rows overtake
    assert new_order[10:] == [8, 9]        # the sunk fts tail


def test_superseded_exclusion(env):
    """B-6: superseded renders leave the union unless the purpose names
    a version (--include-superseded lifts the exclusion)."""
    aid = _asset(env, "book/ch01.md")
    env.conn.execute("UPDATE assets SET lifecycle='superseded' "
                     "WHERE asset_id=?", (aid,))
    env.conn.commit()
    out = _recommend(env, "椭圆")
    assert aid not in [r["asset_id"] for r in out["rows"]]
    out2 = _recommend(env, "椭圆", include_superseded=True)
    assert aid in [r["asset_id"] for r in out2["rows"]]


def test_interleave_alters_served_order(env, monkeypatch):
    """Team-draft served order + the coin off for the call."""
    def fake_model_score(row, timeout=300):
        probs = {o["id"]: 0.001 for o in row["options"]}
        last = row["options"][-2]["id"]
        probs[last] = 0.997
        return {"pick": last, "confidence": 0.99, "probabilities": probs,
                "tokens": 100, "ms": 5.0}
    monkeypatch.setattr(rec, "model_score", fake_model_score)
    monkeypatch.setattr(rec, "model_installed", lambda: True)
    s = _open(env)
    base = rec.recommend(env.conn, "椭圆", model="v0",
                         session=s["session_uid"], seed=7)
    out = rec.recommend(env.conn, "椭圆", model="v0",
                        session=s["session_uid"], seed=7, interleave=True)
    d = _detail(env, out["event_id"])
    assert d["experiment"] == {"coin": 0.0, "interleave": True}
    assert out["interleave"] is True
    # the same seed + same candidates: interleave reorders the served
    # list (R0's head and the model's head alternate)
    assert [r["asset_id"] for r in out["rows"]] != \
           [r["asset_id"] for r in base["rows"]]


def test_abstain_raw(env, monkeypatch):
    """The raw none threshold is reported as abstain_raw — an
    uncalibrated lean, never a trusted verdict key."""
    def fake_model_score(row, timeout=300):
        probs = {o["id"]: 0.001 for o in row["options"]}
        probs["Z"] = 0.9
        return {"pick": "Z", "confidence": 0.9, "probabilities": probs,
                "tokens": 100, "ms": 5.0}
    monkeypatch.setattr(rec, "model_score", fake_model_score)
    monkeypatch.setattr(rec, "model_installed", lambda: True)
    s = _open(env)
    out = rec.recommend(env.conn, "椭圆", model="v0",
                        session=s["session_uid"])
    assert out["abstain_raw"] is True
    assert "abstain" not in out
    assert any("abstain_raw" in h for h in out["hints"])


def test_sanitize_marker_lock(env):
    """Exactly the render's state markers are stripped; anything
    else prints as data."""
    for m in ("PROFILE", "QUERY", "FILTERS", "EXCLUDED", "RECENT"):
        assert rec._sanitize(f"[{m}] evil") == "evil"
        assert rec._sanitize(f"[{m.lower()}] evil") == "evil"
    # not a marker of this render — data, kept verbatim
    assert rec._sanitize("[CANDIDATES] A 1 photo") == "[CANDIDATES] A 1 photo"


def test_session_test_flag(env):
    """--test marks, annotate --no-test unmarks."""
    dbp = _dbpath(env)
    s = sess.open_session(env.conn, project="/tmp/ae_r26t", test=True)
    meta = env.conn.execute("SELECT meta FROM sessions WHERE session_id=?",
                            (s["session_id"],)).fetchone()[0]
    assert json.loads(meta)["test"] is True
    assert cli_mod.main(["session", "annotate", s["session_uid"],
                         "--no-test", "--db", dbp]) == 0
    meta = env.conn.execute("SELECT meta FROM sessions WHERE session_id=?",
                            (s["session_id"],)).fetchone()[0]
    assert meta is None


def test_probe_and_export_exclude_test_sessions(env):
    """A verification session is not a moment and not training
    data — the probe counts the exclusion, the export drops it."""
    dbp = _dbpath(env)
    aid = _asset(env, "book/ch01.md")
    ts = sess.open_session(env.conn, project="/tmp/ae_r26t",
                           purpose="smoke session", test=True)
    _recommend(env, session=ts["session_uid"])
    ls = _open(env, project="/tmp/ae_r26l", purpose="椭圆目的")
    sess.record_event(env.conn, "extract", asset_id=aid,
                      session=ls["session_uid"], implicit=False,
                      purpose_note="椭圆目的")
    cov = rec.coverage_probe(env.conn)
    assert cov["excluded_test_sessions"] >= 1
    assert all(m["session_id"] != ts["session_id"]
               for m in cov["per_moment"])
    exp = rec.export_for_train(env.conn, include_unresolved=True)
    assert exp["test_sessions_excluded"] >= 1
    for line in (exp["lines"] or []):
        assert json.loads(line)["session_id"] != ts["session_id"]


def test_synthetic_contract(env):
    """The sim's virtual user: `--synthetic` marks, the moment rule
    and the export exclude it (never the gate, the dev/holdout split,
    or the promotion count), and the doctor counts it."""
    dbp = _dbpath(env)
    aid = _asset(env, "book/ch01.md")
    ss = sess.open_session(env.conn, project="/tmp/ae_r27sim",
                           purpose="simulated purpose", synthetic=True)
    meta = json.loads(env.conn.execute(
        "SELECT meta FROM sessions WHERE session_id=?",
        (ss["session_id"],)).fetchone()[0])
    assert meta["synthetic"] is True
    _recommend(env, session=ss["session_uid"])
    sess.record_event(env.conn, "extract", asset_id=aid,
                      session=ss["session_uid"], implicit=False,
                      purpose_note="simulated purpose")
    # record_event rides the caller's transaction — the CLI twin
    # opens its own connection, so commit first
    env.conn.commit()
    jm = rec.journal_moments(env.conn)
    assert jm["excluded_synthetic"] >= 1
    assert all(m["session_id"] != ss["session_id"] for m in jm["moments"])
    cov = rec.coverage_probe(env.conn)
    assert cov["excluded_synthetic_sessions"] >= 1
    exp = rec.export_for_train(env.conn, include_unresolved=True)
    assert exp["synthetic_sessions_excluded"] >= 1
    for line in (exp["lines"] or []):
        assert json.loads(line)["session_id"] != ss["session_id"]
    # the SIM's own export: --include-synthetic ships the virtual user
    exp2 = rec.export_for_train(env.conn, include_unresolved=True,
                                include_synthetic=True)
    assert exp2["synthetic_sessions_excluded"] == 0
    assert any(json.loads(line)["session_id"] == ss["session_id"]
               for line in (exp2["lines"] or []))
    # the doctor counts it
    jh = service.doctor_payload(env.conn)["journal_hygiene"]
    assert jh["synthetic_sessions"] >= 1
    # annotate toggles both directions (CLI twin)
    assert cli_mod.main(["session", "annotate", ss["session_uid"],
                         "--no-synthetic", "--db", dbp]) == 0
    meta = json.loads(env.conn.execute(
        "SELECT meta FROM sessions WHERE session_id=?",
        (ss["session_id"],)).fetchone()[0] or "{}")
    assert "synthetic" not in meta
    # the MCP twin: open + annotate carry the mark
    s2 = mcp_mod.TOOL_FUNCS["session"](
        env.conn, {"action": "open", "project": "/tmp/ae_r27sim2",
                   "synthetic": True})
    assert s2["meta"] and json.loads(s2["meta"])["synthetic"] is True
    mcp_mod.TOOL_FUNCS["session"](
        env.conn, {"action": "annotate", "session": s2["session_uid"],
                   "no_synthetic": True})
    meta = json.loads(env.conn.execute(
        "SELECT meta FROM sessions WHERE session_id=?",
        (s2["session_id"],)).fetchone()[0] or "{}")
    assert "synthetic" not in meta


def test_export_dropped_by_cap(env):
    """The cap's victims ride the report — a silent truncation is
    unauditable."""
    dbp = _dbpath(env)
    s = _open(env, project="/tmp/ae_r26cap")
    _recommend(env, session=s["session_uid"])
    _recommend(env, "椭圆 几何", session=s["session_uid"])
    exp = rec.export_for_train(env.conn, include_unresolved=True,
                               session_cap=1)
    assert exp["events"] == 1
    assert exp["dropped_by_cap"]["count"] == 1
    assert exp["dropped_by_cap"]["event_ids"]


def test_moment_keys(env):
    """Q3: a session with recommend events yields one moment PER
    recommend event (key = the event, slate = the stored candidates);
    an extract-only session yields stated purposes only — inherited
    purposes do not create a moment."""
    s = _open(env, project="/tmp/ae_r26m1", purpose="session-level")
    out = _recommend(env, session=s["session_uid"])
    aid = _asset(env, "book/ch01.md")
    sess.record_event(env.conn, "extract", asset_id=aid,
                      session=s["session_uid"], implicit=False)
    jm = rec.journal_moments(env.conn)
    rec_m = [m for m in jm["moments"] if m["source"] == "recommend"]
    assert len(rec_m) == 1
    assert rec_m[0]["key"] == f"rec-{out['event_id']}"
    assert aid in rec_m[0]["slate"]
    # extract-only session: the stated purpose is a moment, the
    # inherited one is not
    s2 = _open(env, project="/tmp/ae_r26m2", purpose="session purpose")
    sess.record_event(env.conn, "extract", asset_id=aid,
                      session=s2["session_uid"], implicit=False,
                      purpose_note="stated purpose")
    sess.record_event(env.conn, "extract", asset_id=aid,
                      session=s2["session_uid"], implicit=False)
    # ^ inherits the session purpose + the purpose_inherited flag
    jm2 = rec.journal_moments(env.conn, project="/tmp/ae_r26m2")
    ext = [m for m in jm2["moments"] if m["session_id"] == s2["session_id"]]
    assert len(ext) == 1
    assert ext[0]["source"] == "extract"
    assert ext[0]["purpose"] == "stated purpose"
    assert ext[0]["slate"] is None


def test_journal_purge(env):
    """Retention: purge deletes events older than --before (dry-run
    counts first); sessions stay."""
    s = _open(env, project="/tmp/ae_r26p")
    _recommend(env, session=s["session_uid"])
    n0 = env.conn.execute(
        "SELECT COUNT(*) FROM asset_events WHERE session_id=?",
        (s["session_id"],)).fetchone()[0]
    r = rec.purge_journal(env.conn, before="2099-01-01", dry_run=True)
    assert r["deleted"] == n0 and r["dry_run"] is True
    assert n0 == env.conn.execute(
        "SELECT COUNT(*) FROM asset_events WHERE session_id=?",
        (s["session_id"],)).fetchone()[0]
    r = rec.purge_journal(env.conn, before="2000-01-01")
    assert r["deleted"] == 0
    r = rec.purge_journal(env.conn, before="2099-01-01")
    assert r["deleted"] == n0
    assert env.conn.execute("SELECT COUNT(*) FROM sessions "
                            "WHERE session_id=?",
                            (s["session_id"],)).fetchone()[0] == 1


def test_journal_cli_and_doctor(env):
    """The CLI dispatch + the doctor hygiene line."""
    dbp = _dbpath(env)
    s = _open(env, project="/tmp/ae_r26jd")
    _recommend(env, session=s["session_uid"])
    assert cli_mod.main(["journal", "purge", "--before", "2099-01-01",
                         "--dry-run", "--json", "--db", dbp]) == 0
    out = service.doctor_payload(env.conn)
    jh = out["journal_hygiene"]
    assert jh["events"] >= 1 and jh["oldest"]
    assert isinstance(jh["abs_path_events"], int)
    assert isinstance(jh["noop_scans"], int)
    assert "test_sessions" in jh and "over_cap_sessions" in jh


# ------------------------------------------------- prompt identity

_FAKE_JEVFMT = '''\
VERSION = "fake_v1"
import hashlib, json


def short_hash(text, n=16):
    return hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest()[:n]


def from_systemone(state, spec, qid="q"):
    crit = spec.get("criteria", {})
    return {"state": state, "type": "choice",
            "instructions": spec.get("instructions", ""),
            "options": [{"id": str(k), "criterion": v}
                        for k, v in crit.items()]}


def messages(row, order=None):
    order = ([o["id"] for o in row["options"]] if order is None
             else list(order))
    content = ("Evidence:\\n" + row["state"] + "\\n\\nQuestion: "
               + row["instructions"] + "\\nOptions:\\n"
               + "\\n".join(o["id"] + ": " + (o["criterion"] or "")
                            for o in row["options"]))
    return ([{"role": "system", "content": "S"},
             {"role": "user", "content": content}], order)
'''


def test_kernel_identity_rides_event_and_export(env, monkeypatch, tmp_path):
    """kernel_ver + prompt_template_hash ride the event and the
    startlux export — the train/serve prompt identity is visible at
    the record level, not just implied by the row hash."""
    kd = tmp_path / "kernel"
    pkg = kd / "startlux_decision"
    pkg.mkdir(parents=True)
    (pkg / "jevfmt.py").write_text(_FAKE_JEVFMT, encoding="utf-8")
    (pkg / "other.py").write_text("X = 1\n", encoding="utf-8")
    monkeypatch.setenv("AE_REC_KERNEL", str(kd))
    rec._PT_CACHE.clear()
    kv = rec.kernel_ver()
    pth = rec.prompt_template_hash()
    assert kv and len(kv) == 16
    assert pth and pth.startswith("fake_v1:")
    s = _open(env, project="P")
    out = _recommend(env, "椭圆", project="P", session=s["session_uid"])
    d = json.loads(env.conn.execute(
        "SELECT detail FROM asset_events WHERE event_id=?",
        (out["event_id"],)).fetchone()[0])
    assert d["kernel_ver"] == kv
    assert d["prompt_template_hash"] == pth
    # the event is still pending (no extract yet) — the manifest
    # carries identity for every status, not just accepted
    res = rec.export_for_train(env.conn, fmt="startlux",
                               include_unresolved=True)
    line = json.loads(res["lines"][0])
    assert line["meta"]["kernel_ver"] == kv
    assert line["meta"]["prompt_template_hash"] == pth
    # a kernel change moves BOTH hashes (the template bytes included)
    (pkg / "other.py").write_text("X = 2\n", encoding="utf-8")
    assert rec.kernel_ver() != kv
    (pkg / "jevfmt.py").write_text(_FAKE_JEVFMT.replace("fake_v1",
                                                        "fake_v2"),
                                   encoding="utf-8")
    rec._PT_CACHE.clear()
    assert rec.prompt_template_hash().startswith("fake_v2:")
