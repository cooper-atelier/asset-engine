import io
import json

from asset_engine import mcp as mcp_mod


def _run(env, messages):
    stdin = io.StringIO("".join(json.dumps(m) + "\n" for m in messages))
    stdout = io.StringIO()
    mcp_mod.serve(env.conn, stdin=stdin, stdout=stdout)
    return [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]


def test_initialize_toolslist_search(env):
    resps = _run(env, [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "search", "arguments": {"query": "椭圆"}}},
    ])
    assert len(resps) == 3  # notification gets no response
    init = resps[0]["result"]
    assert init["serverInfo"]["name"] == "asset-engine"
    assert init["protocolVersion"] == "2024-11-05"
    tools = resps[1]["result"]["tools"]
    assert len(tools) == 20
    assert {t["name"] for t in tools} == {
        "scan", "search", "recommend", "get", "tag", "rate", "relate",
        "annotate", "works",
        "similar", "doctor", "fetch", "session", "vec",
        "import", "optimize_report", "optimize_apply", "stats", "export_sidecars", "db",
    }
    content = resps[2]["result"]["content"]
    assert content[0]["type"] == "text"
    result = json.loads(content[0]["text"])
    assert any(r["path"].endswith("ch01.md") for r in result["rows"])


def test_unknown_tool_and_method(env):
    resps = _run(env, [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "bogus", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 2, "method": "bogus/method"},
    ])
    assert resps[0]["result"]["isError"] is True
    assert "unknown tool" in resps[0]["result"]["content"][0]["text"]
    assert resps[1]["error"]["code"] == -32601


def test_tools_call_get_and_stats(env):
    resps = _run(env, [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "get", "arguments": {"ref": "book/ch01.md"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "stats", "arguments": {}}},
    ])
    bundle = json.loads(resps[0]["result"]["content"][0]["text"])
    assert bundle["sha256"]
    assert any(l["path"].endswith("ch01.md") for l in bundle["locations"])
    s = json.loads(resps[1]["result"]["content"][0]["text"])
    assert s["assets"] == 10


def test_search_filters_object(env):
    """The schema keeps 14 top-level params and moves the rarer
    surface into `filters`; the handler merges it (unknown keys error
    instead of silently returning the unfiltered page)."""
    tool = next(t for t in mcp_mod._TOOLS if t["name"] == "search")
    props = tool["inputSchema"]["properties"]
    assert len(props) == 15                      # 14 top-level + filters
    filt = props["filters"]["properties"]
    assert "era" in filt and "min_width" in filt and "diverse" in filt
    # the merge works (kind is TOP-level; category is a filters key)
    resp = mcp_mod.TOOL_FUNCS["search"](
        env.conn, {"query": "椭圆", "filters": {"category": "docs"}})
    assert resp["rows"] and all(r["category"] == "docs"
                                for r in resp["rows"])
    # subject via filters (the convenience merge)
    r2 = mcp_mod.TOOL_FUNCS["search"](
        env.conn, {"filters": {"subject": ["seal"]}})
    assert all(any(t.startswith("subject:") for t in r["tags"])
               for r in r2["rows"])
    # unknown key errors
    import pytest
    with pytest.raises(ValueError, match="unknown filters key"):
        mcp_mod.TOOL_FUNCS["search"](env.conn, {"filters": {"nonsense": 1}})


def _run_raw(env, text: str) -> list:
    stdin = io.StringIO(text)
    stdout = io.StringIO()
    mcp_mod.serve(env.conn, stdin=stdin, stdout=stdout)
    return [json.loads(l) for l in stdout.getvalue().splitlines() if l.strip()]


def test_protocol_abuse(env):
    """Invalid JSON / missing id / duplicate id / unknown method /
    oversized payload / blank line — the line loop answers what it can
    and never dies mid-stream."""
    dup = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    lines = [
        "not json at all",                                  # -32700
        json.dumps({"jsonrpc": "2.0", "method": "ping"}),  # no id
        json.dumps(dup),
        json.dumps(dup),                                   # duplicate id
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "bogus/method"}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "search",
                               "arguments": {"query": "x" * 200_000}}}),
        json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "search", "arguments": "notadict"}}),
        "",                                                # blank line
    ]
    resps = _run_raw(env, "".join(l + "\n" for l in lines))
    # (id, code) pairs — the parse error and the no-id ping BOTH carry
    # id None, so a dict keyed by id would collide
    pairs = [(r.get("id"), (r.get("error") or {}).get("code")) for r in resps]
    ids = {i for i, _ in pairs}
    assert any(c == -32700 for _, c in pairs)               # parse error
    assert None in ids                                      # no-id answered
    id1 = [r for r in resps if r.get("id") == 1]
    assert len(id1) == 2                                    # both dups answered
    assert 2 in ids and 3 in ids and 4 in ids
    assert dict((i, c) for i, c in pairs if i == 2)[2] == -32601
    r3 = next(r for r in resps if r.get("id") == 3)
    assert json.loads(r3["result"]["content"][0]["text"])["rows"] == []