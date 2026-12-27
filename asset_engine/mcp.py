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
from . import near as near_mod
from . import scan as scan_mod
from . import session as session_mod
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
            "reextract": {"type": "boolean", "description": "re-run extractors on unchanged files (backfill dims/text)"},
            "limit": {"type": "integer", "description": "max files to consider"},
        }),
    },
    {
        "name": "search",
        "description": "Facet + FTS5 + tag search. tags = AND; tag_not = exclusion; tag_ns constrains bare-tag namespaces. Free text: CJK terms (or --substring) match FTS-prefix OR description-bigram OR path/body LIKE (R12-1/R13); --expand ORs synonym/alias targets; --media presets visual/audio kinds with the hero x2 prior on CURATED hero rows (R17-1/R18-1), --hero narrows to photo/plate/vector; curated filters to tagged/described/rated assets (R18-2); kind accepts a list or comma string and category aliases (R13-3). Response: {rows, hints, media_hits, hero_hits}.",
        "inputSchema": _schema({
            "query": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "tag_ns": {"type": "string"},
            "tag_not": {"type": "array", "items": {"type": "string"}},
            "category": {"type": "string"},
            "kind": {"type": ["string", "array"], "items": {"type": "string"}},
            "exclude_kind": {"type": ["string", "array"], "items": {"type": "string"}},
            "media": {"type": "boolean"}, "hero": {"type": "boolean"},
            "curated": {"type": "boolean"},
            "substring": {"type": "boolean"}, "expand": {"type": "boolean"},
            "subtype": {"type": "string"}, "topic": {"type": "string"},
            "project": {"type": "string"}, "root": {"type": "string"},
            "license": {"type": "string"}, "status": {"type": "string"},
            "lifecycle": {"type": "string"}, "rating_min": {"type": "number"},
            "min_bytes": {"type": "integer"}, "max_bytes": {"type": "integer"},
            "publishable": {"type": "boolean"},
            "has_dims": {"type": "boolean"},
            "exact": {"type": "boolean"}, "diverse": {"type": "boolean"},
            "diverse_threshold": {"type": "integer",
                                  "description": "max Hamming distance for "
                                  "diverse (default 5, the `ae similar` "
                                  "metric; R21 P1-8)"},
            "diverse_stem": {"type": "boolean",
                             "description": "diverse: also fold on "
                             "tag-overlap + filename-stem prefix — opt-in "
                             "(R22 N2)"},
            "min_width": {"type": "integer"}, "max_width": {"type": "integer"},
            "min_height": {"type": "integer"}, "max_height": {"type": "integer"},
            "orient": {"type": "string",
                       "enum": ["portrait", "landscape", "square"]},
            "era": {"type": "string"}, "medium": {"type": "string"},
            "subject": {"type": ["string", "array"], "items": {"type": "string"}},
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
        "description": "Tag management: add/remove (ref+tags, source='manual'; "
                       "manual beats rule/manifest/scan), alias_add/alias_remove/"
                       "alias_list/parent_add/parent_remove/parent_list (name+target; "
                       "parents are declarative hints, no query-time inheritance), "
                       "or bulk (file: a jsonl of {ref|refs, tags, ns?} lines — "
                       "the batch entry, R21 P1-6).",
        "inputSchema": _schema({
            "action": {"type": "string", "enum": [
                "add", "remove", "alias_add", "alias_remove", "alias_list",
                "parent_add", "parent_remove", "parent_list", "bulk"]},
            "ref": {"type": "string"}, "name": {"type": "string"},
            "target": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "ns": {"type": "string", "description": "namespace for bare tags"},
            # add/remove need ref+tags; the alias_/parent_ actions need
            # name+target (required is the union: "action" only)
            "note": {"type": "string"},
            "file": {"type": "string",
                     "description": "action=bulk: jsonl file path on the "
                                    "server's filesystem"},
        }, ["action"]),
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
        "description": "Deep-merge a JSON object into assets.meta (the EAV escape "
                       "hatch), or pass text_file to write/overwrite texts.body "
                       "(the SLM backfill path; FTS refreshes).",
        "inputSchema": _schema({
            "ref": {"type": "string"}, "meta": {"type": "object"},
            "text_file": {"type": "string"},
        }, ["ref"]),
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
            "keep_tree": {"type": "boolean", "description": "with recursive: preserve the walked directory structure under the destination"},
            "dry_run": {"type": "boolean", "description": "plan only: per-file {src,dest,kind,category,sha,dedupe} without touching disk or DB"},
            "dropped": {"type": "array", "items": {"type": "object"},
                        "description": "agent-written list of deliberately dropped files ({path,bytes,reason,...}), merged into --report"},
            "force": {"type": "boolean"},
            "purpose": {"type": "string",
                        "description": "journal: why these assets entered"},
            "session": {"type": "string",
                        "description": "journal target (uid|id; default: "
                                      "resolve — explicit > AE_SESSION > "
                                      "newest open; R21 P0-2)"},
            "allow_closed": {"type": "boolean",
                             "description": "with session: append to a "
                             "closed session instead of erroring (R22 N3)"},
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
        "description": "Export .ae/<relpath>.json sidecar mirrors per location (DB is source of truth). dry_run previews without writing; only_tagged/skip_kinds filter.",
        "inputSchema": _schema({
            "root": {"type": "string"}, "out": {"type": "string"},
            "dry_run": {"type": "boolean"}, "only_tagged": {"type": "boolean"},
            "skip_kinds": {"type": "string", "description": "comma-separated kinds"},
        }),
    },
    {
        "name": "doctor",
        "description": "Environment + db health report (R18 P0-5): db_path + resolution source, roots with location counts, assets/locations, curated coverage, FTS drift (check_fts), last_seen, config file contents, shim status — 'which db am I in, is it healthy'.",
        "inputSchema": _schema({}),
    },
    {
        "name": "fetch",
        "description": "Wikimedia Commons search -> download (sha256-URL cache, real UA + 429/5xx backoff) -> import into out_dir with per-file rights (imageinfo extmetadata or forced license/credit) + a provenance row (R18 §2.8). Not a crawler: one source, image search -> fetch -> import. width snaps to the standard table (1280/960/500/330).",
        "inputSchema": _schema({
            "query": {"type": "string"},
            "limit": {"type": "integer"},
            "width": {"type": "integer"},
            "out_dir": {"type": "string"},
            "cache_dir": {"type": "string"},
            "license": {"type": "string"},
            "credit": {"type": "string"},
            "role": {"type": "string"},
            "work_id": {"type": "integer"},
            "root": {"type": "string"},
            "purpose": {"type": "string",
                        "description": "journal: why these assets entered"},
            "session": {"type": "string",
                        "description": "journal target (uid|id; default: "
                                      "resolve — explicit > AE_SESSION > "
                                      "newest open; R21 P0-2)"},
            "allow_closed": {"type": "boolean",
                             "description": "with session: append to a "
                             "closed session instead of erroring (R22 N3)"},
        }, ["query"]),
    },
    {
        "name": "session",
        "description": "Session journal: what moved, when, why. open/note/close/annotate write; list/show/assets/touched/find/gaps read (find = LIKE over purposes and notes). Active-session resolution: explicit `session` ref > AE_SESSION env > newest open; an explicit ref is STRICT (a bogus one errors, R21 P0-1). A second open for a project with one open errors unless allow_multiple (R21 P0-2). import/checkout/get/relate hooks journal automatically (deposit/extract/read events + note/relate); note is the on-demand '在储存之前做了什么' entry; gaps is the ask-user queue — sessions AND events without a purpose, with the repair path annotate --event (R21 P0-3); show hides read events unless all.",
        "inputSchema": _schema({
            "action": {"type": "string",
                       "enum": ["open", "note", "close", "annotate", "list",
                                "show", "assets", "touched", "find", "gaps"]},
            "session": {"type": "string",
                        "description": "session uid or id (default: resolve)"},
            "project": {"type": "string"},
            "harness": {"type": "string"},
            "harness_session_id": {"type": "string"},
            "purpose": {"type": "string"},
            "text": {"type": "string",
                     "description": "note text (action=note) or the text "
                                    "to search (action=find)"},
            "note": {"type": "string",
                     "description": "note event text (action=annotate)"},
            "event": {"type": "integer",
                      "description": "event id (action=annotate, from gaps) "
                                     "- fills the event's purpose_note"},
            "allow_multiple": {"type": "boolean",
                               "description": "action=open: permit a second "
                               "open session for the same project"},
            "all": {"type": "boolean",
                    "description": "action=show: include read events"},
            "since": {"type": "string"},
            "status": {"type": "string", "enum": ["open", "closed"]},
            "ref": {"type": "string",
                    "description": "asset ref (action=touched)"},
        }, ["action"]),
    },
    {
        "name": "db",
        "description": "db info | reindex_fts | check_fts | gc — check_fts audits DB<->FTS drift per tag (R15-1); gc collects superseded-missing assets older than days days (dry_run previews with the same output shape).",
        "inputSchema": _schema({
            "action": {"type": "string",
                       "enum": ["info", "reindex_fts", "check_fts", "gc"]},
            "days": {"type": "integer"}, "dry_run": {"type": "boolean"},
        }, ["action"]),
    },
    {
        "name": "similar",
        "description": "Find-similar (R12-6): the seed asset's closest near-duplicate pairs (dHash Hamming, report-only — nothing is moved). seed = id/sha256/path. limit=None-ish via all=true for every within-threshold pair.",
        "inputSchema": _schema({
            "ref": {"type": "string"},
            "threshold": {"type": "integer"},
            "limit": {"type": "integer"},
            "all": {"type": "boolean"},
        }, ["ref"]),
    },
]

TOOL_FUNCS = {}


def _tool_scan(conn, args):
    return scan_mod.scan(conn, roots=args.get("roots") or None,
                         rehash=bool(args.get("rehash")), limit=args.get("limit"),
                         reextract=bool(args.get("reextract")))


def _tool_search(conn, args):
    keys = ("query", "tags", "tag_ns", "tag_not", "category", "kind", "exclude_kind",
            "media", "hero", "curated", "substring", "expand", "exact", "diverse",
            "diverse_threshold", "diverse_stem",
            "subtype", "topic",
            "project", "root", "license", "status", "lifecycle", "rating_min", "min_bytes",
            "max_bytes", "has_dims", "publishable", "min_width", "max_width",
            "min_height", "max_height", "orient", "era", "medium",
            "limit", "offset")
    kw = {k: args[k] for k in keys if k in args}
    # R18 P2: subject = --tag subject:X convenience (same merge as the CLI)
    subj = args.get("subject")
    if subj:
        if isinstance(subj, str):
            subj = [subj]
        kw["tags"] = list(kw.get("tags") or []) + [f"subject:{s}" for s in subj]
    # R14-5: one shape for CLI --json and MCP — {rows, hints, media_hits,
    # hero_hits}; R18 P0-4: the db identity rides along on both surfaces
    resp = search_mod.search_response(conn, **kw)
    resp["db_path"] = conn.execute("PRAGMA database_list").fetchone()[2]
    resp["assets"] = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    # R21 P0-4: config-db warnings ride hints (same plumbing as the CLI;
    # the server shares the process, so _IDENTITY is current)
    from . import cli as cli_mod  # lazy: cli imports mcp at dispatch time
    w = cli_mod._IDENTITY.get("warnings")
    if w:
        resp["hints"][1:1] = list(w)
    return resp


def _tool_doctor(conn, args):
    from . import cli as cli_mod  # lazy: cli must not import mcp at module level
    return cli_mod._doctor_payload(conn)


def _tool_fetch(conn, args):
    from . import fetch as fetch_mod
    return fetch_mod.fetch(
        conn, args["query"],
        limit=args.get("limit", 10), width=args.get("width", 1280),
        out_dir=args.get("out_dir", "fetch-out"),
        cache_dir=args.get("cache_dir"),
        license_=args.get("license"), credit=args.get("credit"),
        role=args.get("role", "source"), work_id=args.get("work_id"),
        root=args.get("root"), purpose=args.get("purpose"),
        session=args.get("session"),
        allow_closed=bool(args.get("allow_closed", False)))


def _tool_similar(conn, args):
    return near_mod.near_duplicates(
        conn, threshold=args.get("threshold", 5),
        limit=None if args.get("all") else args.get("limit", 200),
        seed=args["ref"])


def _tool_session(conn, args):
    action = args.get("action")
    ref = args.get("session")
    if action == "open":
        return session_mod.open_session(
            conn, project=args.get("project"), harness=args.get("harness"),
            harness_session_id=args.get("harness_session_id"),
            purpose=args.get("purpose"),
            allow_multiple=bool(args.get("allow_multiple", False)))
    if action == "note":
        text = args.get("text")
        if not text:
            raise ValueError("action=note needs text")
        s = session_mod.note_session(conn, ref, text)
        return s
    if action == "close":
        s = session_mod.close_session(conn, ref)
        if s is None:
            raise ValueError(f"no such session: {ref}")
        return s
    if action == "annotate":
        if args.get("event") is not None:
            # R21 P0-3: the event-level repair path
            if args.get("purpose") is None:
                raise ValueError("annotate --event needs purpose")
            return session_mod.annotate_event(
                conn, int(args["event"]), args["purpose"])
        if args.get("purpose") is None and args.get("note") is None:
            raise ValueError("annotate needs purpose and/or note")
        if session_mod.resolve(conn, ref) is None and ref is None:
            session_mod.resolve_or_open(conn)  # implicit open
        s = session_mod.annotate_session(
            conn, ref, purpose=args.get("purpose"), note=args.get("note"))
        if s is None:
            raise ValueError(f"no such session: {ref}")
        return s
    if action == "list":
        return {"sessions": session_mod.list_sessions(
            conn, project=args.get("project"), since=args.get("since"),
            status=args.get("status"))}
    if action == "show":
        data = session_mod.show(conn, ref,
                                include_reads=bool(args.get("all", False)))
        if data is None:
            raise ValueError(f"no such session: {ref}")
        return data
    if action == "assets":
        data = session_mod.session_assets(conn, ref)
        if data is None:
            raise ValueError(f"no such session: {ref}")
        return data
    if action == "touched":
        r = args.get("ref")
        if not r:
            raise ValueError("action=touched needs ref")
        data = session_mod.touched(conn, r)
        if data is None:
            raise ValueError(f"unresolved ref: {r}")
        return data
    if action == "find":
        if not args.get("text"):
            raise ValueError("action=find needs text")
        return {"matches": session_mod.find(conn, args["text"])}

    if action == "gaps":
        return session_mod.gaps(conn, project=args.get("project"),
                                since=args.get("since"))
    raise ValueError(f"unknown session action: {action}")


def _tool_get(conn, args):
    bundle = search_mod.asset_bundle(conn, args["ref"])
    if bundle is None:
        raise ValueError(f"unresolved ref: {args['ref']}")
    return bundle


def _tool_tag(conn, args):
    action = args.get("action")
    if action == "bulk":
        from . import importer as importer_mod
        try:
            return importer_mod.tag_bulk_file(conn, args["file"])
        except (ValueError, OSError) as e:
            raise ValueError(str(e))
    if action in ("alias_add", "alias_remove", "alias_list",
                  "parent_add", "parent_remove", "parent_list"):
        if action == "alias_add":
            tid = dbmod.add_tag_alias(conn, args["name"], args["target"])
            conn.commit()
            return {"alias": args["name"], "tag_id": tid, "target": args["target"]}
        if action == "alias_remove":
            n = dbmod.remove_tag_alias(conn, args["name"])
            conn.commit()
            return {"alias": args["name"], "removed": n}
        if action == "alias_list":
            return dbmod.list_tag_aliases(conn)
        if action == "parent_add":
            dbmod.add_tag_parent(conn, args["name"], args["target"])
            conn.commit()
            return {"child": args["name"], "parent": args["target"]}
        if action == "parent_remove":
            n = dbmod.remove_tag_parent(conn, args["name"], args["target"])
            conn.commit()
            return {"child": args["name"], "parent": args["target"], "removed": n}
        return dbmod.list_tag_parents(conn)
    aid = search_mod.resolve_ref(conn, args["ref"])
    if aid is None:
        raise ValueError(f"unresolved ref: {args['ref']}")
    tags = args.get("tags") or []
    removed = search_mod.edit_tags(conn, aid, action, tags, note=args.get("note"),
                                   namespace=args.get("ns"))
    if action == "add":
        return {"asset_id": aid, "added": tags}
    return {"asset_id": aid, "removed": removed}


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
    sess = session_mod.resolve(conn)  # P2: mirrors _cmd_relate — a
    # mid-session relate is stamped source='session' and journaled
    # note/relate (the session identity the bare flag would lose).
    changed = relations_mod._write_relation(
        conn, src, dst, args["type"], "session" if sess else "manual",
        args.get("note"), validate=not args.get("force", False),
    )  # N5
    if sess:
        session_mod.record_event(
            conn, "note", "relate", session=sess, purpose_note=args.get("note"),
            detail={"src": src, "dst": dst, "type": args["type"]})
    conn.commit()
    return {"src": src, "dst": dst, "type": args["type"], "changed": changed,
            "session": sess["session_uid"] if sess else None}


def _tool_annotate(conn, args):
    aid = search_mod.resolve_ref(conn, args["ref"])
    if aid is None:
        raise ValueError(f"unresolved ref: {args['ref']}")
    tf = args.get("text_file")
    if tf:
        from . import extract as extract_mod

        with open(tf, encoding="utf-8") as f:
            body = f.read()
        chars = extract_mod.write_body(conn, aid, body)
        search_mod.upsert_fts_row(conn, aid)
        conn.commit()
        return {"asset_id": aid, "chars": chars, "source": tf}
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
        role=args.get("role") or "asset", tags=args.get("tags"),
        topic=args.get("topic"), project=args.get("project"),
        license_=args.get("license"), credit=args.get("credit"),
        link=args.get("link") or "hardlink", report=args.get("report"),
        keep_tree=bool(args.get("keep_tree")), dry_run=bool(args.get("dry_run")),
        dropped=args.get("dropped"),
        recursive=bool(args.get("recursive")), force=bool(args.get("force")),
        purpose=args.get("purpose"), session=args.get("session"),
        allow_closed=bool(args.get("allow_closed", False)),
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
    sk = args.get("skip_kinds") or ()
    if isinstance(sk, str):
        sk = tuple(x for x in sk.split(",") if x)
    return sidecars_mod.export_sidecars(
        conn, root=args.get("root"), out=args.get("out"),
        dry_run=bool(args.get("dry_run", False)),
        only_tagged=bool(args.get("only_tagged", False)),
        skip_kinds=sk,
    )  # R4-3: silent arg drops used to turn dry_run into a real write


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
            **session_mod.journal_stats(conn),
        }
    if action == "reindex_fts":
        return {"fts_rows": search_mod.reindex_fts(conn)}
    if action == "check_fts":
        return dbmod.check_fts(conn)
    if action == "gc":
        return dbmod.gc_assets(conn, days=int(args.get("days", 30)),
                               dry_run=bool(args.get("dry_run", False)))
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
    "similar": _tool_similar,
    "doctor": _tool_doctor,
    "fetch": _tool_fetch,
    "session": _tool_session,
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
        if not isinstance(arguments, dict):
            arguments = {}
        func = TOOL_FUNCS.get(name)
        if func is None:
            return _resp(msg_id, {
                "content": [{"type": "text", "text": f"unknown tool: {name}"}],
                "isError": True,
            })
        # R4-3 root cause: the JSON-RPC layer never checked arguments, so a
        # typo'd or undeclared key was silently dropped — "dry_run" that
        # degraded into a real write. Unknown keys now error out.
        allowed = next((set(t["inputSchema"].get("properties", {}))
                        for t in _TOOLS if t["name"] == name), None)
        unknown = sorted(k for k in arguments if allowed is None or k not in allowed)
        if unknown:
            return _resp(msg_id, {
                "content": [{"type": "text",
                             "text": f"unknown argument(s) for {name}: {', '.join(unknown)}"}],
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