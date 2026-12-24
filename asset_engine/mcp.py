"""Hand-rolled MCP stdio server (``ae mcp``).

Newline-delimited JSON-RPC 2.0, one message per line; protocolVersion echo
``2024-11-05``. No threads, no async — a synchronous line loop. 14 tools map
onto core functions. Unknown method -> ``-32601``; bad JSON line ->
``-32700``; unknown tool -> ``isError``.
"""

from __future__ import annotations

import json
import sys
from typing import IO

from . import __version__
from . import adopt
from . import db as dbmod
from . import importer as importer_mod
from . import optimize as optimize_mod
from . import relations as relations_mod
from . import scan as scan_mod
from . import search as search_mod
from . import sidecars as sidecars_mod

PROTOCOL_VERSION = "2024-11-05"


def _schema(props: dict, required: list[str] | None = None) -> dict:
    s: dict = {"type": "object", "properties": props}
    if required:
        s["required"] = required
    return s


_TOOLS = [
    {
        "name": "scan",
        "description": "Scan registered roots (or named ones): scan_state cache, sha256 identity, hardlink merge into one asset with N locations.",
        "inputSchema": _schema({
            "roots": {"type": "array", "items": {"type": "string"}, "description": "root names; default: all registered"},
            "rehash": {"type": "boolean", "description": "force re-hash even when scan_state hits"},
            "limit": {"type": "integer", "description": "max files to consider"},
        }),
    },
    {
        "name": "search",
        "description": "Facet + FTS5 + tag search. tags = AND; tag_not = exclusion; tag_ns constrains bare-tag namespaces. Free text: prefix match with path/text LIKE fallback.",
        "inputSchema": _schema({
            "query": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "tag_ns": {"type": "string"},
            "tag_not": {"type": "array", "items": {"type": "string"}},
            "category": {"type": "string"}, "kind": {"type": "string"},
            "subtype": {"type": "string"}, "topic": {"type": "string"},
            "project": {"type": "string"}, "root": {"type": "string"},
            "license": {"type": "string"}, "status": {"type": "string"},
            "lifecycle": {"type": "string"}, "rating_min": {"type": "number"},
            "min_bytes": {"type": "integer"}, "max_bytes": {"type": "integer"},
            "has_dims": {"type": "boolean"},
            "limit": {"type": "integer"}, "offset": {"type": "integer"},
        }),
    },
    {
        "name": "get",
        "description": "Full asset bundle: ref = asset_id | sha256 | path (absolute, root-relative, manifest id). Returns row + locations + tags + relations (both directions) + works + rights + provenance + text head + meta.",
        "inputSchema": _schema({"ref": {"type": "string"}}, ["ref"]),
    },
    {
        "name": "tag",
        "description": "Add/remove tags (source='manual'; manual beats rule/manifest/scan).",
        "inputSchema": _schema({
            "action": {"type": "string", "enum": ["add", "remove"]},
            "ref": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "ns": {"type": "string", "description": "namespace for bare tags"},
            "note": {"type": "string"},
        }, ["action", "ref", "tags"]),
    },
    {
        "name": "rate",
        "description": "Set an asset rating (separate from tags).",
        "inputSchema": _schema({
            "ref": {"type": "string"}, "rating": {"type": "number"}, "note": {"type": "string"},
        }, ["ref", "rating"]),
    },
    {
        "name": "relate",
        "description": "Manual relation src->dst (type: generated-by | version-of | translation-of | part-of | duplicate-of | variant-of | source-of).",
        "inputSchema": _schema({
            "src": {"type": "string"}, "dst": {"type": "string"},
            "type": {"type": "string"}, "note": {"type": "string"},
            "force": {"type": "boolean"},
        }, ["src", "dst", "type"]),
    },
    {
        "name": "annotate",
        "description": "Deep-merge a JSON object into assets.meta (the EAV escape hatch).",
        "inputSchema": _schema({"ref": {"type": "string"}, "meta": {"type": "object"}}, ["ref", "meta"]),
    },
    {
        "name": "works",
        "description": "Works model: list | show | add | part_add | merge.",
        "inputSchema": _schema({
        "action": {"type": "string", "enum": ["list", "show", "add", "part_add", "merge"]},
        "kind": {"type": "string"},
        "work_id": {"type": "integer"},
        "title": {"type": "string"}, "dir": {"type": "string"},
        "root_id": {"type": "integer"}, "meta": {"type": "object"},
        "ref": {"type": "string"}, "role": {"type": "string"},
        "position": {"type": "integer"}, "note": {"type": "string"},
        "keep_id": {"type": "integer"}, "into_id": {"type": "integer"},
    }, ["action"]),
    },
    {
        "name": "import",
        "description": "Deposit files: place them under a root (dedupe by sha256 first — already-present files are reported, not re-placed, but deposit metadata still applies), ingest via the scan pipeline, apply facet/tag/work/rights metadata, optionally write a deposit report JSON. Default link=hardlink shares inodes with the source (in-place edits propagate on rescan); use copy for editable artifacts.",
        "inputSchema": _schema({
            "paths": {"type": "array", "items": {"type": "string"}},
            "root": {"type": "string"}, "to": {"type": "string"},
            "work_id": {"type": "integer"}, "role": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "topic": {"type": "string"}, "project": {"type": "string"},
            "license": {"type": "string"}, "credit": {"type": "string"},
            "link": {"type": "string", "enum": ["hardlink", "copy", "move"]},
            "report": {"type": "string"}, "recursive": {"type": "boolean"},
            "force": {"type": "boolean"},
        }, ["paths"]),
    },
    {
        "name": "optimize_report",
        "description": "Evaluate optimize rules over assets; INSERT proposals (state='proposed') under a new report run. Returns run_id + per-rule counts.",
        "inputSchema": _schema({"rules": {"type": "array", "items": {"type": "string"}}}),
    },
    {
        "name": "optimize_apply",
        "description": "Apply proposed/filtered proposals from a report run (non-interactive). quarantine_dir opts into moving files (never deletes).",
        "inputSchema": _schema({
            "run_id": {"type": "integer"},
            "rules": {"type": "array", "items": {"type": "string"}},
            "actions": {"type": "array", "items": {"type": "string"}},
            "quarantine_dir": {"type": "string"},
        }, ["run_id"]),
    },
    {
        "name": "stats",
        "description": "Counts by root/category/kind/lifecycle/status, bytes, works, proposals.",
        "inputSchema": _schema({}),
    },
    {
        "name": "export_sidecars",
        "description": "Export .ae/<relpath>.json sidecar mirrors per location (DB is source of truth).",
        "inputSchema": _schema({
            "root": {"type": "string"}, "out": {"type": "string"},
        }),
    },
    {
        "name": "db",
        "description": "db info | reindex_fts.",
        "inputSchema": _schema({"action": {"type": "string", "enum": ["info", "reindex_fts"]}}, ["action"]),
    },
]

TOOL_FUNCS = {}


def _tool_scan(conn, args):
    return scan_mod.scan(conn, roots=args.get("roots") or None,
                         rehash=bool(args.get("rehash")), limit=args.get("limit"))


def _tool_search(conn, args):
    keys = ("query", "tags", "tag_ns", "tag_not", "category", "kind", "subtype", "topic",
            "project", "root", "license", "status", "lifecycle", "rating_min", "min_bytes",
            "max_bytes", "has_dims", "limit", "offset")
    return search_mod.search(conn, **{k: args[k] for k in keys if k in args})


def _tool_get(conn, args):
    bundle = search_mod.asset_bundle(conn, args["ref"])
    if bundle is None:
        raise ValueError(f"unresolved ref: {args['ref']}")
    return bundle


def _tool_tag(conn, args):
    action = args.get("action")
    aid = search_mod.resolve_ref(conn, args["ref"])
    if aid is None:
        raise ValueError(f"unresolved ref: {args['ref']}")
    tags = args.get("tags") or []
    if action == "add":
        for name in tags:
            dbmod.add_tag(conn, aid, name, source="manual", note=args.get("note"),
                          namespace=args.get("ns"))
        conn.commit()
        return {"asset_id": aid, "added": tags}
    if action == "remove":
        removed = sum(dbmod.remove_tag(conn, aid, name) for name in tags)
        conn.commit()
        return {"asset_id": aid, "removed": removed}
    raise ValueError(f"unknown tag action: {action}")


def _tool_rate(conn, args):
    aid = search_mod.resolve_ref(conn, args["ref"])
    if aid is None:
        raise ValueError(f"unresolved ref: {args['ref']}")
    v = dbmod.set_rating(conn, aid, args["rating"], args.get("note"))  # N6
    conn.commit()
    return {"asset_id": aid, "rating": v}


def _tool_relate(conn, args):
    src = search_mod.resolve_ref(conn, args["src"])
    dst = search_mod.resolve_ref(conn, args["dst"])
    if src is None or dst is None:
        raise ValueError("unresolved ref")
    changed = relations_mod._write_relation(
        conn, src, dst, args["type"], "manual", args.get("note"),
        validate=not args.get("force", False),
    )  # N5
    conn.commit()
    return {"src": src, "dst": dst, "type": args["type"], "changed": changed}


def _tool_annotate(conn, args):
    aid = search_mod.resolve_ref(conn, args["ref"])
    if aid is None:
        raise ValueError(f"unresolved ref: {args['ref']}")
    patch = args["meta"]
    if not isinstance(patch, dict):
        raise ValueError("--meta must be a JSON object")  # N4
    row = conn.execute("SELECT meta FROM assets WHERE asset_id=?", (aid,)).fetchone()
    try:
        meta = json.loads(row["meta"]) if row and row["meta"] else {}
    except (ValueError, TypeError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}

    def merge(dst, src):
        for k, v in src.items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                merge(dst[k], v)
            else:
                dst[k] = v

    merge(meta, patch)
    conn.execute("UPDATE assets SET meta=? WHERE asset_id=?",
                 (json.dumps(meta, ensure_ascii=False), aid))
    conn.commit()
    return {"asset_id": aid, "meta": meta}


def _tool_import(conn, args):
    return importer_mod.import_paths(
        conn,
        args.get("paths") or [],
        root=args.get("root"), to=args.get("to"), work_id=args.get("work_id"),
        role=args.get("role") or "supplement", tags=args.get("tags"),
        topic=args.get("topic"), project=args.get("project"),
        license_=args.get("license"), credit=args.get("credit"),
        link=args.get("link") or "hardlink", report=args.get("report"),
        recursive=bool(args.get("recursive")), force=bool(args.get("force")),
    )


def _tool_works(conn, args):
    action = args.get("action")
    if action == "list":
        return adopt.works_list(conn, kind=args.get("kind"))
    if action == "add":
        work_id = adopt.works_add(
            conn, args["title"], kind=args.get("kind") or "project",
            dirpath=args.get("dir"), root_id=args.get("root_id"),
            meta=args.get("meta"),
        )
        conn.commit()
        return {"work_id": work_id, "title": args["title"], "kind": args.get("kind") or "project"}
    if action == "show":
        w = adopt.works_show(conn, int(args["work_id"]))
        if w is None:
            raise ValueError(f"no such work: {args['work_id']}")
        return w
    if action == "part_add":
        aid = search_mod.resolve_ref(conn, args["ref"])
        if aid is None:
            raise ValueError(f"unresolved ref: {args['ref']}")
        adopt.work_part_add(conn, int(args["work_id"]), aid, args["role"],
                            position=args.get("position"), note=args.get("note"))
        conn.commit()
        return {"work_id": args["work_id"], "asset_id": aid, "role": args["role"]}
    # (merge falls through below)
    if action == "merge":
        return adopt.works_merge(conn, int(args["keep_id"]), int(args["into_id"]))
    raise ValueError(f"unknown works action: {action}")


def _tool_optimize_report(conn, args):
    return optimize_mod.optimize_report(conn, rules=args.get("rules"))


def _tool_optimize_apply(conn, args):
    return optimize_mod.optimize_apply(
        conn, int(args["run_id"]), rules=args.get("rules"), actions=args.get("actions"),
        quarantine_dir=args.get("quarantine_dir"), decided_by="mcp",
    )


def _tool_stats(conn, args):
    return search_mod.stats(conn)


def _tool_export_sidecars(conn, args):
    return sidecars_mod.export_sidecars(conn, root=args.get("root"), out=args.get("out"))


def _tool_db(conn, args):
    action = args.get("action")
    if action == "info":
        return {
            "db_version": dbmod.db_version(conn),
            "schema_version": dbmod.SCHEMA_VERSION,
            "assets": conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0],
            "locations": conn.execute("SELECT COUNT(*) FROM locations").fetchone()[0],
            "works": conn.execute("SELECT COUNT(*) FROM works").fetchone()[0],
            "fts_rows": conn.execute("SELECT COUNT(*) FROM assets_fts").fetchone()[0],
            "proposals": conn.execute("SELECT COUNT(*) FROM optimize_proposals").fetchone()[0],
        }
    if action == "reindex_fts":
        return {"fts_rows": search_mod.reindex_fts(conn)}
    raise ValueError(f"unknown db action: {action}")


TOOL_FUNCS = {
    "scan": _tool_scan,
    "search": _tool_search,
    "get": _tool_get,
    "tag": _tool_tag,
    "rate": _tool_rate,
    "relate": _tool_relate,
    "annotate": _tool_annotate,
    "works": _tool_works,
    "import": _tool_import,
    "optimize_report": _tool_optimize_report,
    "optimize_apply": _tool_optimize_apply,
    "stats": _tool_stats,
    "export_sidecars": _tool_export_sidecars,
    "db": _tool_db,
}


# ------------------------------------------------------------------ JSON-RPC loop

def _resp(msg_id, result) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _err(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle_message(conn, msg: dict) -> dict | None:
    """One JSON-RPC message -> response dict, or None for notifications."""
    method = msg.get("method")
    msg_id = msg.get("id")
    if method == "initialize":
        return _resp(msg_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "asset-engine", "version": __version__},
        })
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return _resp(msg_id, {})
    if method == "tools/list":
        return _resp(msg_id, {"tools": _TOOLS})
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        func = TOOL_FUNCS.get(name)
        if func is None:
            return _resp(msg_id, {
                "content": [{"type": "text", "text": f"unknown tool: {name}"}],
                "isError": True,
            })
        try:
            result = func(conn, arguments)
            return _resp(msg_id, {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, default=str)}],
            })
        except Exception as e:  # tool errors surface as isError, not protocol errors
            return _resp(msg_id, {
                "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}],
                "isError": True,
            })
    if msg_id is not None:
        return _err(msg_id, -32601, f"method not found: {method}")
    return None


def serve(conn, stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> None:
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp = {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32700, "message": "parse error"}}
            stdout.write(json.dumps(resp) + "\n")
            stdout.flush()
            continue
        resp = handle_message(conn, msg)
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()