"""tests/test_vec.py — the v2 rung's embedding recall (design §3 v2).

Two test layers, matching the two halves of vec.py:

- the QUOTA UNION inside search — the query vector is monkeypatched
  and the asset vectors are crafted rows, so membership, dedup, the
  tail displacement, the filter application and the degradation
  paths are exact;
- the EMBEDDER MECHANICS — a stdlib fake worker (bag-of-token hash,
  16 dims) through the real subprocess protocol: build, incremental
  resume, rebuild, prune, the worker restart, and the query-side
  degradation.

The real bge-m3 weights are the measurements gate's job (the doctor
probe + the benchmark repo), not a unit test's — CI has no macOS and
no 2.2 GB of weights.
"""

from __future__ import annotations

import json
import struct
import sys

import pytest

import asset_engine.vec as vec
from asset_engine import cli as cli_mod
from asset_engine import db as dbmod
from asset_engine import mcp as mcp_mod
from asset_engine import search as search_mod
from asset_engine import service

DIM = 16


# ------------------------------------------------------------------ helpers

def _fp16(vals) -> bytes:
    vals = [float(v) for v in vals]
    return struct.pack("<%de" % len(vals), *vals)


def _onehot(i: int = 0) -> bytes:
    v = [0.0] * DIM
    v[i] = 1.0
    return _fp16(v)


_FAKE = """
import base64, json, re, struct, sys
DIM = 16
def _vec(text):
    v = [0.0] * DIM
    for tok in re.findall(r"[a-z0-9]+|[\\u4e00-\\u9fff]", text.lower()):
        v[sum(map(ord, tok)) % DIM] += 1.0
    n = sum(x * x for x in v) ** 0.5 or 1.0
    return struct.pack("<%de" % DIM, *[x / n for x in v])
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    vecs = []
    for i, t in req["texts"]:
        vecs.append([i, base64.b64encode(_vec(t)).decode()])
    print(json.dumps({"vecs": vecs, "ms": 0.1}), flush=True)
"""


def _fake_env(monkeypatch, tmp_path):
    """The fake worker through the real protocol: AE_VEC_WORKER is the
    test seam, AE_VEC_PY the running interpreter, the model path a
    dummy (the fake ignores its argv)."""
    script = tmp_path / "fake_embedder.py"
    script.write_text(_FAKE, encoding="utf-8")
    monkeypatch.setenv("AE_VEC_WORKER", str(script))
    monkeypatch.setenv("AE_VEC_PY", sys.executable)
    monkeypatch.setenv("AE_VEC_MODEL_PATH", str(tmp_path))
    monkeypatch.delenv("AE_VEC_MODEL", raising=False)
    monkeypatch.delenv("AE_VEC_DIR", raising=False)
    return script


def _put_vec_bytes(conn, aid, raw: bytes, model="fake", dim: int | None = None):
    dim = dim or len(raw) // 2
    conn.execute(
        """INSERT INTO asset_vecs(asset_id, model, dim, vec, built_at)
           VALUES(?,?,?,?,?)
           ON CONFLICT(asset_id, model) DO UPDATE
           SET vec=excluded.vec, dim=excluded.dim, built_at=excluded.built_at""",
        (aid, model, dim, raw, "2027-01-01T00:00:00Z"))
    conn.commit()


def _put_vec(conn, aid, vals, model="fake", dim=DIM):
    _put_vec_bytes(conn, aid, _fp16(vals), model, dim)


def _craft(conn, monkeypatch, specs: dict, qvec: bytes | None = None):
    """Crafted vectors (first dim = cosine against the one-hot query)
    + the monkeypatched query embedder. specs: asset_id -> first dim."""
    for aid, d in specs.items():
        v = [0.0] * DIM
        v[0] = d
        if len(specs) > 1:
            v[1] = 0.05          # a second dim so the vectors differ
        _put_vec(conn, aid, v)
    monkeypatch.setattr(vec, "embed_query",
                        lambda text, **kw: qvec or _onehot())


def _vec_rows(rows):
    return [r for r in rows if r.get("vec_cos") is not None]


# ------------------------------------------------------------------ resolution

def test_worker_argv_seam_order(monkeypatch, tmp_path):
    script = tmp_path / "fake_embedder.py"
    script.write_text(_FAKE, encoding="utf-8")
    monkeypatch.setenv("AE_VEC_PY", sys.executable)
    monkeypatch.setenv("AE_VEC_MODEL_PATH", str(tmp_path / "m"))
    monkeypatch.setenv("AE_VEC_WORKER", str(script))
    argv = vec.worker_argv()
    assert argv == [sys.executable, str(script), str(tmp_path / "m")]
    # No AE_VEC_WORKER, no embed.py in the dir -> the inline source
    monkeypatch.delenv("AE_VEC_WORKER")
    monkeypatch.setenv("AE_VEC_DIR", str(tmp_path))
    argv = vec.worker_argv()
    assert argv[0] == sys.executable and argv[-1] == str(tmp_path / "m")
    assert "-c" in argv and "AutoTokenizer" in argv[2]


def test_model_label_default_and_env(monkeypatch):
    assert vec.model_label() == "bge-m3"
    assert vec.model_label("x") == "x"
    monkeypatch.setenv("AE_VEC_MODEL", "env-model")
    assert vec.model_label() == "env-model"


# ------------------------------------------------------------------ vec_text

def test_vec_text_composition(env):
    aid = env.asset_at("book/ch01.md")
    text = vec.vec_text(env.conn, aid)
    assert "ch01.md" in text              # the path leads
    assert "椭圆曲线的一章" in text        # the body rides behind
    long = vec.vec_text(env.conn, aid, max_chars=4)
    assert "椭圆曲线的一章" not in long.splitlines()[-1] or \
        len(long.splitlines()[-1]) <= 4


def test_vec_text_truncates_desc(env):
    aid = env.asset_at("book/ch01.md")
    text = vec.vec_text(env.conn, aid, max_chars=3)
    last = text.splitlines()[-1]
    assert len(last) <= 3


# ------------------------------------------------------------------ fake worker

def test_embed_texts_basic(monkeypatch, tmp_path):
    _fake_env(monkeypatch, tmp_path)
    out = vec.embed_texts([(1, "alpha beta"), (2, "gamma")], batch=2)
    assert [i for i, _ in out] == [1, 2]
    assert all(len(b) == DIM * 2 for _, b in out)


def test_embed_texts_batching(monkeypatch, tmp_path):
    _fake_env(monkeypatch, tmp_path)
    texts = [(i, f"tok{i} common") for i in range(10)]
    out = vec.embed_texts(texts, batch=4)
    assert len(out) == 10


def test_worker_restart(monkeypatch, tmp_path):
    _fake_env(monkeypatch, tmp_path)
    argv = vec.worker_argv()
    w = vec._get_worker(argv)
    w.request({"texts": [(0, "alpha")], "batch": 4, "max_len": 64}, 60)
    assert w.loads == 1
    w.kill()
    out = vec.embed_texts([(0, "alpha")], batch=4)
    assert len(out) == 1
    assert vec._get_worker(argv).loads >= 1


def test_embed_query_degrades(monkeypatch, tmp_path):
    _fake_env(monkeypatch, tmp_path)
    monkeypatch.setenv("AE_VEC_WORKER", str(tmp_path / "nope.py"))
    vec._WORKERS.clear()
    assert vec.embed_query("alpha") is None


def test_embed_query_empty(monkeypatch, tmp_path):
    _fake_env(monkeypatch, tmp_path)
    assert vec.embed_query("   ") is None


# ------------------------------------------------------------------ build

def test_build_stores_and_is_incremental(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    out = vec.build(env.conn)
    assert out["built"] > 5 and out["dim"] == DIM
    assert out["model"] == "bge-m3"
    n = env.conn.execute("SELECT COUNT(*) FROM asset_vecs").fetchone()[0]
    assert n == out["built"]
    out2 = vec.build(env.conn)
    assert out2["built"] == 0 and out2["already"] == n


def test_build_limit_and_resume(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    out = vec.build(env.conn, limit=3)
    assert out["built"] == 3
    out = vec.build(env.conn)
    assert out["built"] > 3 and out["already"] >= 3
    total = env.conn.execute("SELECT COUNT(*) FROM asset_vecs").fetchone()[0]
    assert total == out["built"] + out["already"]


def test_build_rebuild_replaces(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    vec.build(env.conn, limit=4)
    out = vec.build(env.conn, limit=4, rebuild=True)
    assert out["built"] == 4
    assert env.conn.execute(
        "SELECT COUNT(*) FROM asset_vecs").fetchone()[0] == 4


def test_build_prune(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    vec.build(env.conn, limit=5)
    # The FK cascade covers gc's deletes; prune is the manual half for
    # orphans the cascade never saw — a row for a dead asset_id,
    # inserted with the FK off (the seam the docstring names)
    env.conn.commit()
    env.conn.execute("PRAGMA foreign_keys=OFF")
    env.conn.execute(
        """INSERT INTO asset_vecs(asset_id, model, dim, vec, built_at,
                                  text_ver, max_len)
           VALUES(999999, 'bge-m3', ?, ?, '2027-01-01T00:00:00Z', ?, 512)""",
        (DIM, _fp16([0.1] * DIM), vec.TEXT_VER))
    env.conn.execute("PRAGMA foreign_keys=ON")
    out = vec.build(env.conn, limit=5, prune=True)
    assert out["pruned"] == 1
    assert env.conn.execute(
        "SELECT COUNT(*) FROM asset_vecs WHERE asset_id=999999").fetchone()[0] == 0


# ------------------------------------------------------------------ table

def test_active_model_latest_and_override(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    vec.build(env.conn, limit=3, model="m1")
    ids = [r["asset_id"] for r in env.conn.execute(
        "SELECT asset_id FROM asset_vecs WHERE model='m1'")]
    for aid in ids:
        v = [0.5] + [0.0] * 15
        env.conn.execute(
            """INSERT INTO asset_vecs(asset_id, model, dim, vec, built_at)
               VALUES(?, 'm2', ?, ?, '2099-01-01T00:00:00Z')""",
            (aid, DIM, _fp16(v)))
    env.conn.commit()
    assert vec.active_model(env.conn) == "m2"
    assert vec.cosine_top(env.conn, _onehot(), 2, "m1")  # override works
    info = vec.vec_info(env.conn)
    assert {m["model"] for m in info["models"]} == {"m1", "m2"}
    assert info["active"] == "m2"
    assert info["coverage_pct"] is not None


def test_cosine_top_order(monkeypatch, tmp_path, env):
    ids = sorted(r["asset_id"] for r in env.conn.execute("SELECT asset_id FROM assets"))
    a, b, c = ids[0], ids[1], ids[2]
    _put_vec(env.conn, a, [0.3] + [0.9] * 15)
    _put_vec(env.conn, b, [0.9] + [0.1] * 15)
    _put_vec(env.conn, c, [0.6] + [0.4] * 15)
    top = vec.cosine_top(env.conn, _onehot(), 3)
    assert [i for i, _ in top] == [b, c, a]
    assert top[0][1] > top[1][1] > top[2][1]


# ------------------------------------------------------------------ the union

def test_union_appends_when_partial(env, monkeypatch):
    ids = {r: env.asset_at(r) for r in
           ("book/ch01.md", "book/zh/ch01_zh.md", "a.png", "book/fig/fig01.png",
            "draft_v1.md")}
    _craft(env.conn, monkeypatch, {
        ids["book/ch01.md"]: 0.9,       # in the FTS page — deduped
        ids["book/zh/ch01_zh.md"]: 0.85,  # in the page — deduped
        ids["a.png"]: 0.8,
        ids["book/fig/fig01.png"]: 0.75,
        ids["draft_v1.md"]: 0.7,
    })
    rows = search_mod.search(env.conn, query="椭圆", limit=5, vec_k=3)
    assert len(rows) == 5
    vrows = _vec_rows(rows)
    assert [r["asset_id"] for r in vrows] == [ids["a.png"],
                                              ids["book/fig/fig01.png"],
                                              ids["draft_v1.md"]]
    assert "vec" in (vrows[0].get("why") or [])
    assert vrows[0]["vec_cos"] > vrows[1]["vec_cos"]


def test_union_displaces_when_full(env, monkeypatch):
    ids = {r: env.asset_at(r) for r in
           ("book/ch01.md", "book/zh/ch01_zh.md", "a.png")}
    _craft(env.conn, monkeypatch, {
        ids["book/ch01.md"]: 0.9, ids["book/zh/ch01_zh.md"]: 0.85,
        ids["a.png"]: 0.8,
    })
    rows = search_mod.search(env.conn, query="椭圆", limit=2, vec_k=1)
    assert len(rows) == 2
    # FTS keeps its head (whichever of the two ranks first); the vec
    # tier takes the tail seat
    assert rows[0]["asset_id"] in (ids["book/ch01.md"],
                                   ids["book/zh/ch01_zh.md"])
    assert rows[1]["asset_id"] == ids["a.png"]
    assert rows[1]["vec_cos"] is not None


def test_union_dedup_and_cap(env, monkeypatch):
    ids = {r: env.asset_at(r) for r in
           ("book/ch01.md", "book/zh/ch01_zh.md", "a.png", "draft_v1.md")}
    _craft(env.conn, monkeypatch, {
        ids["book/ch01.md"]: 0.9, ids["book/zh/ch01_zh.md"]: 0.85,
        ids["a.png"]: 0.8, ids["draft_v1.md"]: 0.7,
    })
    stats: dict = {}
    rows = search_mod.search(env.conn, query="椭圆", limit=9, vec_k=10,
                             stats=stats)
    assert stats["vec"]["added"] == 2          # only the two not in the page
    assert len({r["asset_id"] for r in rows}) == len(rows)


def test_union_applies_filters(env, monkeypatch):
    ids = {r: env.asset_at(r) for r in
           ("draft_v1.md", "book/fig/fig01.png", "a.png")}
    fig_kind = env.conn.execute("SELECT kind FROM assets WHERE asset_id=?",
                                (ids["book/fig/fig01.png"],)).fetchone()[0]
    _craft(env.conn, monkeypatch, {
        ids["draft_v1.md"]: 0.95,              # doc kind — filtered out
        ids["book/fig/fig01.png"]: 0.9,
        ids["a.png"]: 0.85,
    })
    rows = search_mod.search(env.conn, query="draft", kind=fig_kind, vec_k=5)
    assert rows, "the image-kind vec members must fill the empty FTS page"
    assert all(r["kind"] == fig_kind for r in rows)
    assert ids["draft_v1.md"] not in {r["asset_id"] for r in rows}


def test_union_no_vectors(env, monkeypatch):
    stats: dict = {}
    rows = search_mod.search(env.conn, query="椭圆", limit=5, vec_k=3,
                             stats=stats)
    assert stats["vec"] == {"model": None, "error": "no vectors built"}
    assert not _vec_rows(rows)


def test_union_degrades_hint(env, monkeypatch):
    monkeypatch.setattr(vec, "embed_query", lambda text, **kw: None)
    ids = env.asset_at("book/ch01.md")
    _put_vec(env.conn, ids, [0.9] + [0.0] * 15)
    stats: dict = {}
    resp = search_mod.search_response(env.conn, query="椭圆", vec_k=3,
                                      stats=stats)
    assert stats["vec"]["error"] == "embed failed"
    assert any("vec tier degraded" in h for h in resp["hints"])


def test_union_skipped_without_query(env, monkeypatch):
    ids = env.asset_at("a.png")
    _put_vec(env.conn, ids, [0.9] + [0.0] * 15)
    stats: dict = {}
    search_mod.search(env.conn, tags=["font"], vec_k=3, stats=stats)
    assert "vec" not in stats


# ------------------------------------------------------------------ tier attribution

def test_tier_membership_vec_above_like():
    """The vec tier sits above like in first-path-wins attribution — a
    union member CAN carry `like` in why (it also matches lexically),
    but the recall path that seated it is the vec tier."""
    import asset_engine.recommend as rec
    rows = [
        {"asset_id": 1, "vec_cos": 0.5, "tags": [], "why": ["like"]},
        {"asset_id": 2, "score_parts": {}, "tags": []},
        {"asset_id": 3, "why": ["like"], "tags": []},
        {"asset_id": 4, "tags": ["椭圆"], "why": []},
    ]
    member = rec.tier_membership(rows, "椭圆", {}, {"taken": set()})
    assert member[1] == "vec"
    assert member[2] == "fts"
    assert member[3] == "like"
    assert member[4] == "profile"
    assert "vec" in rec.QUOTA


# ------------------------------------------------------------------ gc + doctor

def test_gc_prunes_vecs(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    vec.build(env.conn, limit=4)
    victim = env.conn.execute(
        "SELECT asset_id FROM asset_vecs ORDER BY asset_id LIMIT 1").fetchone()[0]
    env.conn.execute(
        """UPDATE assets SET status='missing', lifecycle='superseded',
           last_seen='2020-01-01T00:00:00Z' WHERE asset_id=?""", (victim,))
    # the live-location guard: an asset with a non-gone location is
    # never collected
    env.conn.execute("UPDATE locations SET note='gone' WHERE asset_id=?",
                     (victim,))
    env.conn.commit()
    out = dbmod.gc_assets(env.conn, days=0)
    assert out["collected"] == 1
    assert out["rows"]["asset_vecs"] >= 1
    assert env.conn.execute(
        "SELECT COUNT(*) FROM asset_vecs WHERE asset_id=?",
        (victim,)).fetchone()[0] == 0


def test_doctor_vec_block(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    vec.build(env.conn, limit=3)
    out = service.doctor_payload(env.conn)
    assert out["vec"]["models"][0]["model"] == "bge-m3"
    assert out["vec"]["embedded"] == 3


# ------------------------------------------------------------------ CLI + MCP

def test_cli_vec_build_info_search(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    dbp = str(tmp_path / "assets.db")
    assert cli_mod.main(["--db", dbp, "vec", "build", "--limit", "4",
                         "--json"]) == 0
    assert cli_mod.main(["--db", dbp, "vec", "info", "--json"]) == 0
    assert cli_mod.main(["--db", dbp, "vec", "search", "--query", "alpha",
                         "-k", "3", "--json"]) == 0


def test_cli_search_vec_flag(monkeypatch, tmp_path, env, capsys):
    _fake_env(monkeypatch, tmp_path)
    dbp = str(tmp_path / "assets.db")
    vec.build(env.conn, limit=4)
    target = env.asset_at("draft_v2.md")
    # The build's model label — a "fake"-model row would be invisible.
    # The fake query vector lights the two CJK token dims (椭/圆), not
    # dim 0 — the target gets a COPY of the query vector (cos 1.0, the
    # top rank), not a one-hot the fake query would score zero against.
    qv = vec.embed_query("椭圆")
    assert qv is not None
    _put_vec_bytes(env.conn, target, qv, model="bge-m3")
    assert cli_mod.main(["--db", dbp, "search", "--query", "椭圆",
                         "--vec", "3", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    row = next(r for r in out["rows"] if r["asset_id"] == target)
    assert row["vec_cos"] > 0.9
    assert "vec" in (row.get("why") or [])


def test_cli_recommend_vec_rides_event(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    dbp = str(tmp_path / "assets.db")
    vec.build(env.conn, limit=4)
    assert cli_mod.main(["--db", dbp, "session", "open", "--project",
                         str(env.root), "--json"]) == 0
    assert cli_mod.main(["--db", dbp, "recommend", "椭圆", "--model", "r0",
                         "--vec", "3", "--json"]) == 0
    d = json.loads(env.conn.execute(
        """SELECT detail FROM asset_events WHERE kind='recommend'
            ORDER BY event_id DESC LIMIT 1""").fetchone()[0])
    assert d["filters"].get("vec_k") == 3


def test_mcp_vec_tool(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    vec.build(env.conn, limit=4)
    info = mcp_mod._tool_vec(env.conn, {"action": "info"})
    assert info["models"][0]["model"] == "bge-m3"
    out = mcp_mod._tool_vec(env.conn, {"action": "search", "query": "alpha",
                                       "k": 3})
    assert out["rows"] and out["model"] == "bge-m3"


def test_mcp_search_filters_vec(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    vec.build(env.conn, limit=4)
    out = mcp_mod._tool_search(env.conn, {"query": "椭圆", "limit": 5,
                                          "filters": {"vec_k": 3}})
    assert out["rows"]


def test_mcp_recommend_vec_top_level(monkeypatch, tmp_path, env):
    _fake_env(monkeypatch, tmp_path)
    vec.build(env.conn, limit=4)
    # No session open — the call ranks (the event rides only when one
    # is; the filters recording is asserted through the CLI twin above)
    out = mcp_mod._tool_recommend(env.conn, {"query": "椭圆", "model": "r0",
                                             "vec": 3})
    assert out["rows"] and out["model"] == "r0"


# ------------------------------------------------- reproducible index

def _aid(env, rel):
    # the stored paths carry the platform separator (Windows CI:
    # backslashes) — normalize in SQL, not in the pattern
    return env.conn.execute(
        """SELECT a.asset_id FROM assets a JOIN locations l
             ON l.asset_id=a.asset_id
            WHERE REPLACE(l.path, char(92), '/') LIKE ?
            ORDER BY a.asset_id LIMIT 1""", ("%" + rel,)).fetchone()[0]


def test_vec_text_root_relative(env, monkeypatch):
    """The embedded path is root-relative with the root name — the
    index is portable (the absolute prefix is one machine's)."""
    t = vec.vec_text(env.conn, _aid(env, "book/ch01.md"))
    assert t.startswith("corpus/book/ch01.md")
    assert str(env.root) not in t

    monkeypatch.setattr(vec, "PATH_MAX_CHARS", 12)
    assert len(vec._rel_path(env.conn, _aid(env, "book/ch01.md"))) == 12


def test_build_stamps_and_guard(monkeypatch, tmp_path, env):
    """Every row carries text_ver/max_len; a build finding rows of a
    different generation refuses without --rebuild (the silent-mixing
    case), and vec_info counts the stale rows."""
    _fake_env(monkeypatch, tmp_path)
    out = vec.build(env.conn, limit=4)
    assert out["text_ver"] == vec.TEXT_VER
    row = env.conn.execute(
        "SELECT text_ver, max_len FROM asset_vecs LIMIT 1").fetchone()
    assert row["text_ver"] == vec.TEXT_VER and row["max_len"] == 512
    # a pre-formula row: unknown generation -> stale
    env.conn.execute(
        """UPDATE asset_vecs SET text_ver=NULL WHERE asset_id=
           (SELECT MIN(asset_id) FROM asset_vecs)""")
    env.conn.commit()
    m = next(x for x in vec.vec_info(env.conn)["models"]
             if x["model"] == "bge-m3")
    assert m["stale"] == 1
    with pytest.raises(ValueError, match="--rebuild"):
        vec.build(env.conn, limit=4)
    vec.build(env.conn, limit=4, rebuild=True)
    m = next(x for x in vec.vec_info(env.conn)["models"]
             if x["model"] == "bge-m3")
    assert m["stale"] == 0


def test_query_prefix_rides_queries_only(monkeypatch, tmp_path):
    """The worker sees `prefix` on query requests, never on the doc
    side — the model's asymmetric encoding, verifiable at the seam."""
    log = tmp_path / "reqs.jsonl"
    script = tmp_path / "rec_embedder.py"
    script.write_text(
        "import base64, json, sys\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    req = json.loads(line)\n"
        f"    open({str(log)!r}, 'a').write(json.dumps(req) + chr(10))\n"
        "    vecs = [[i, base64.b64encode(bytes(32)).decode()]\n"
        "            for i, _ in req['texts']]\n"
        "    print(json.dumps({'vecs': vecs, 'ms': 0.1}), flush=True)\n",
        encoding="utf-8")
    monkeypatch.setenv("AE_VEC_WORKER", str(script))
    monkeypatch.setenv("AE_VEC_PY", sys.executable)
    monkeypatch.setenv("AE_VEC_MODEL_PATH", str(tmp_path))
    monkeypatch.setattr(vec, "_WORKERS", {})
    # the default is the bare query (the A/B verdict — the official
    # instruction is an opt-in lever, and a doc embed never carries one)
    monkeypatch.delenv("AE_VEC_QUERY_PREFIX", raising=False)
    vec.embed_query("rose window")
    vec.embed_texts([(1, "doc text")])
    reqs = [json.loads(l)
            for l in log.read_text(encoding="utf-8").splitlines()]
    assert "prefix" not in reqs[0]
    assert "prefix" not in reqs[1]
    # the lever opts the instruction in — queries only
    monkeypatch.setenv("AE_VEC_QUERY_PREFIX", vec._OFFICIAL_QUERY_PREFIX)
    monkeypatch.setattr(vec, "_WORKERS", {})
    vec.embed_query("rose window")
    vec.embed_texts([(2, "doc text")])
    reqs = [json.loads(l)
            for l in log.read_text(encoding="utf-8").splitlines()]
    assert reqs[2]["prefix"] == vec._OFFICIAL_QUERY_PREFIX
    assert "prefix" not in reqs[3]


def test_model_path_local_only(monkeypatch, tmp_path):
    """No HF-id fallback — a missing install is a clear error, not a
    silent 2.3 GB download (the local-first boundary)."""
    monkeypatch.delenv("AE_VEC_MODEL_PATH", raising=False)
    monkeypatch.setenv("AE_VEC_DIR", str(tmp_path))   # no model/ inside
    assert vec.model_path() is None
    assert vec.worker_argv() is None


def test_limit_and_pagination(env, monkeypatch):
    """--vec respects --limit (seats, not an append) and joins the
    FIRST page only — an offset page would repeat members."""
    ids = {r: env.asset_at(r) for r in
           ("book/ch01.md", "book/zh/ch01_zh.md", "a.png",
            "book/fig/fig01.png")}
    _craft(env.conn, monkeypatch, {
        ids["a.png"]: 0.9, ids["book/fig/fig01.png"]: 0.8,
        ids["book/zh/ch01_zh.md"]: 0.7,
    })
    rows = search_mod.search(env.conn, query="椭圆", limit=3, vec_k=25)
    assert len(rows) <= 3
    page2 = search_mod.search(env.conn, query="椭圆", limit=3, vec_k=25,
                              offset=3)
    assert not _vec_rows(page2)


def test_stats_vec_in_response(env, monkeypatch):
    """stats["vec"] rides the response (the cost was hint-only), and
    the page's vec members count toward the media hint."""
    ids = {r: env.asset_at(r) for r in ("book/ch01.md", "a.png")}
    _craft(env.conn, monkeypatch, {ids["a.png"]: 0.9})
    stats: dict = {}
    search_mod.search(env.conn, query="椭圆", limit=5, vec_k=3,
                      stats=stats)
    st = stats["vec"]
    assert st["model"] and st["added"] == 1 and "ms" in st
    assert st.get("media_added") == 1        # a.png is an image
    resp = service.search_payload(env.conn, query="椭圆", limit=5,
                                  vec_k=3)
    assert "vec" in (resp.get("stats") or {})


def test_worker_stderr_tail(monkeypatch, tmp_path):
    """"embedder died" carries the last stderr lines — a diagnosis,
    not a message."""
    script = tmp_path / "dying_embedder.py"
    script.write_text(
        "import sys\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    print('boom: model load failed', file=sys.stderr, flush=True)\n"
        "    sys.exit(3)\n",
        encoding="utf-8")
    monkeypatch.setenv("AE_VEC_WORKER", str(script))
    monkeypatch.setenv("AE_VEC_PY", sys.executable)
    monkeypatch.setenv("AE_VEC_MODEL_PATH", str(tmp_path))
    monkeypatch.setattr(vec, "_WORKERS", {})
    with pytest.raises(EOFError, match="boom"):
        vec.embed_texts([(0, "x")], timeout=10)


def test_vec_info_composition(monkeypatch, tmp_path, env):
    """vec_info reports what the tier embeds (median part sizes) —
    'semantics or filenames' is answerable without opening files."""
    _fake_env(monkeypatch, tmp_path)
    vec.build(env.conn, limit=3)
    info = vec.vec_info(env.conn)
    assert info["text_ver"] == vec.TEXT_VER
    comp = info["composition"]
    assert comp["sample"] >= 1
    assert comp["path_chars_med"] > 0
    assert comp["with_desc_pct"] is not None