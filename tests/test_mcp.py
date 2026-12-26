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
    assert len(tools) == 18
    assert {t["name"] for t in tools} == {
        "scan", "search", "get", "tag", "rate", "relate", "annotate", "works",
        "similar", "doctor", "fetch", "session",
        "import", "optimize_report", "optimize_apply", "stats", "export_sidecars", "db",
    }
    content = resps[2]["result"]["content"]
    assert content[0]["type"] == "text"
    result = json.loads(content[0]["text"])
    assert any(r["path"].endswith("ch01.md") for r in result["rows"])  # R14-5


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