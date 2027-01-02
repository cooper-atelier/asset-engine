"""Hand-rolled MCP stdio server (``ae mcp``).

Newline-delimited JSON-RPC 2.0, one message per line; protocolVersion echo
``2024-11-05``. No threads, no async — a synchronous line loop. 19 tools map
onto core functions. Unknown method -> ``-32601``; bad JSON line ->
``-32700``; unknown tool -> ``isError``.
"""

from __future__ import annotations

import json
import os
import sys
from typing import IO

from . import __version__
from . import adopt
from . import db as dbmod
from . import importer as importer_mod
from . import optimize as optimize_mod
from . import relations as relations_mod
from . import near as near_mod
from . import recommend as recommend_mod
from . import scan as scan_mod
from . import session as session_mod
from . import search as search_mod
from . import service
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
        "description": "Facet + FTS5 + tag search. Top level carries the high-frequency surface (query/kind/tags + the presets + the query-shape knobs); every rarer filter goes in the `filters` object (still schema-documented, merged before the query). Free text: CJK terms ride the body-bigram index (MATCH first), --substring keeps the LIKE tier; --expand ORs synonym/alias targets; --any OR-combines the terms; --media presets visual/audio kinds with the hero x2 prior on CURATED hero rows, --hero narrows to hero kinds; curated filters to tagged/described/rated assets. Response: {rows, hints, media_hits, hero_hits, db_path, assets, ms}; rows carry score/score_parts/why.",
        "inputSchema": _schema({
            "query": {"type": "string"},
            "kind": {"type": ["string", "array"], "items": {"type": "string"}},
            "tags": {"type": "array", "items": {"type": "string"}},
            "media": {"type": "boolean"}, "hero": {"type": "boolean"},
            "curated": {"type": "boolean"},
            "license": {"type": "string"},
            "publishable": {"type": "boolean"},
            "expand": {"type": "boolean"}, "exact": {"type": "boolean"},
            "any": {"type": "boolean"},
            "limit": {"type": "integer"}, "offset": {"type": "integer"},
            "max_ms": {"type": "number",
                       "description": "slow-query budget in ms; past it a "
                       "hint says so (LIKE-tier scan names the char "
                       "count). Labels a hint, does not abort"},
            "filters": {
                "type": "object",
                "description": "the rarer filter surface, merged before "
                               "the query (unknown keys error)",
                "properties": {
                    "category": {"type": "string"},
                    "tag_ns": {"type": "string"},
                    "tag_not": {"type": "array", "items": {"type": "string"}},
                    "exclude_kind": {"type": ["string", "array"],
                                     "items": {"type": "string"}},
                    "subtype": {"type": "string"},
                    "topic": {"type": "string"},
                    "project": {"type": "string"},
                    "root": {"type": "string"},
                    "status": {"type": "string"},
                    "lifecycle": {"type": "string"},
                    "rating_min": {"type": "number"},
                    "min_bytes": {"type": "integer"},
                    "max_bytes": {"type": "integer"},
                    "has_dims": {"type": "boolean"},
                    "substring": {"type": "boolean"},
                    "diverse": {"type": "boolean"},
                    "diverse_threshold": {"type": "integer",
                                          "description": "max Hamming "
                                          "distance for diverse (default "
                                          "5, the `ae similar` metric)"},
                    "diverse_stem": {"type": "boolean",
                                     "description": "diverse: also fold "
                                     "on tag-overlap + filename-stem "
                                     "prefix — opt-in"},
                    "subject": {"type": ["string", "array"],
                                "items": {"type": "string"}},
                    "min_width": {"type": "integer"},
                    "max_width": {"type": "integer"},
                    "min_height": {"type": "integer"},
                    "max_height": {"type": "integer"},
                    "orient": {"type": "string",
                               "enum": ["portrait", "landscape", "square"]},
                    "era": {"type": "string"},
                    "medium": {"type": "string"},
                    "vec_k": {"type": "integer",
                              "description": "vector-recall quota (the v2 "
                              "tier): up to this many cosine-top members "
                              "join the page (0 = lexical only; needs "
                              "`ae vec build`). The CLI dest is --vec"},
                    "vec_model": {"type": "string"},
                },
            },
        }),
    },
    {
        "name": "recommend",
        "description": "The recommendation ladder: engine recall -> R0 rules "
                       "(RRF fusion over the engine's tiers + shrinkage-gated "
                       "reuse) -> house render (25 candidates + none, seeded "
                       "shuffle for position-bias control) -> letter readout "
                       "when routed (one forward pass over the "
                       "option letters) -> recommend event when a session is "
                       "open (stored render, cand_order, R0 control vector, "
                       "soft targets at export). model: auto (route) | r0 | "
                       "v0 | none | shadow. exclude: orient=square|tag:X|"
                       "license=X|kind=X|media (engine-enforced) or free text "
                       "(prompt-only). include_superseded lifts the lifecycle "
                       "hard exclusion; interleave runs the team-draft "
                       "experiment (coin off). Response: {query, model, "
                       "reason, rows (rank/letter/asset_id/r0/p/why), "
                       "none_probability, abstain_raw (uncalibrated), "
                       "path_mix, tokens, event_id, profile_src, hints, ms}.",
        "inputSchema": _schema({
            "query": {"type": "string"},
            "k": {"type": "integer"},
            "model": {"type": "string",
                      "description": "auto (route) | r0 | v0 | v1[:tag] | "
                                     "none | shadow"},
            "session": {"type": "string"},
            "project": {"type": "string"},
            "exclude": {"type": "array", "items": {"type": "string"}},
            "explore": {"type": "integer"},
            "seed": {"type": "integer"},
            "kind": {"type": ["string", "array"], "items": {"type": "string"}},
            "tags": {"type": "array", "items": {"type": "string"}},
            "media": {"type": "boolean"}, "hero": {"type": "boolean"},
            "curated": {"type": "boolean"},
            "license": {"type": "string"},
            "publishable": {"type": "boolean"},
            "expand": {"type": "boolean"},
            "any": {"type": "boolean"},
            "exact": {"type": "boolean"},
            "substring": {"type": "boolean"},
            "include_superseded": {"type": "boolean"},
            "interleave": {"type": "boolean"},
            "vec": {"type": "integer",
                    "description": "vector-recall quota: up to this many "
                                   "cosine-top members join the slate "
                                   "(0 = lexical only; needs `ae vec build`)"},
            "vec_model": {"type": "string"},
            "filters": {"type": "object",
                        "description": "the rarer recall params the engine "
                                       "enforces (tag_not, orient, category, "
                                       "subtype, topic, root, era, medium, "
                                       "min/max width/height, rating_min, "
                                       "lifecycle, status, ...)",
                        "additionalProperties": True},
        }, ["query"]),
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
                       "the batch entry).",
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
                                      "newest open)"},
            "allow_closed": {"type": "boolean",
                             "description": "with session: append to a "
                             "closed session instead of erroring"},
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
        "description": "Environment + db health report: db_path + resolution source, roots with location counts, assets/locations, curated coverage, FTS drift (check_fts), last_seen, config file contents, shim status — 'which db am I in, is it healthy'.",
        "inputSchema": _schema({}),
    },
    {
        "name": "fetch",
        "description": "Wikimedia Commons search -> download (sha256-URL cache, real UA + 429/5xx backoff) -> import into out_dir with per-file rights (imageinfo extmetadata or forced license/credit) + a provenance row. Not a crawler: one source, image search -> fetch -> import. width snaps to the standard table (1280/960/500/330).",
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
                                      "newest open)"},
            "allow_closed": {"type": "boolean",
                             "description": "with session: append to a "
                             "closed session instead of erroring"},
        }, ["query"]),
    },
    {
        "name": "session",
        "description": "Session journal: what moved, when, why. open/note/close/annotate write; list/show/assets/touched/find/gaps read (find = LIKE over purposes and notes). Active-session resolution: explicit `session` ref > AE_SESSION env > newest open; an explicit ref is STRICT (a bogus one errors). A second open for a project with one open errors unless allow_multiple. import/checkout/get/relate hooks journal automatically (deposit/extract/read events + note/relate); note is the on-demand '在储存之前做了什么' entry; gaps is the ask-user queue — sessions AND events without a purpose, with the repair path annotate --event; show hides read events unless all.",
        "inputSchema": _schema({
            "action": {"type": "string",
                       "enum": ["open", "note", "close", "annotate", "list",
                                "show", "assets", "touched", "find", "gaps",
                                "export"]},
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
            "test": {"type": "boolean",
                     "description": "verification session (open/annotate): "
                     "the coverage probe, the export and the backtest "
                     "exclude it; annotate test=false unmarks"},
            "no_test": {"type": "boolean",
                        "description": "action=annotate: clear the test mark"},
            "synthetic": {"type": "boolean",
                          "description": "simulated session (open/annotate): "
                          "the virtual user — never the gate, the "
                          "dev/holdout split, or the promotion count; "
                          "annotate synthetic=false unmarks"},
            "no_synthetic": {"type": "boolean",
                             "description": "action=annotate: clear the "
                             "synthetic mark"},
            "all": {"type": "boolean",
                    "description": "action=show: include read events"},
            "since": {"type": "string"},
            "status": {"type": "string", "enum": ["open", "closed"]},
            "ref": {"type": "string",
                    "description": "asset ref (action=touched)"},
            "for_train": {"type": "boolean",
                          "description": "action=export: required intent "
                                         "marker"},
            "out": {"type": "string",
                    "description": "action=export: output path (default: "
                                   "the jsonl lines)"},
            "format": {"type": "string", "enum": ["jsonl", "startlux"],
                       "description": "action=export: envelope (startlux = "
                                      "the interchange shape, not the "
                                      "training renderer)"},
            "include_unresolved": {"type": "boolean",
                                   "description": "action=export: also emit "
                                                  "miss/superseded/pending "
                                                  "windows (eval/audit; the "
                                                  "default exports accepted "
                                                  "only)"},
            "session_cap": {"type": "integer",
                            "description": "action=export: max samples per "
                                           "session (default 20)"},
            "include_synthetic": {"type": "boolean",
                                  "description": "action=export: the SIM's "
                                  "own export — include the synthetic "
                                  "(virtual-user) sessions; the real "
                                  "library never passes this"},
        }, ["action"]),
    },
    {
        "name": "db",
        "description": "db info | reindex_fts | check_fts | gc — check_fts audits DB<->FTS drift per tag; gc collects superseded-missing assets older than days days (dry_run previews with the same output shape).",
        "inputSchema": _schema({
            "action": {"type": "string",
                       "enum": ["info", "reindex_fts", "check_fts", "gc"]},
            "days": {"type": "integer"}, "dry_run": {"type": "boolean"},
        }, ["action"]),
    },
    {
        "name": "similar",
        "description": "Find-similar: the seed asset's closest near-duplicate pairs (dHash Hamming, report-only — nothing is moved). seed = id/sha256/path. limit=None-ish via all=true for every within-threshold pair.",
        "inputSchema": _schema({
            "ref": {"type": "string"},
            "threshold": {"type": "integer"},
            "limit": {"type": "integer"},
            "all": {"type": "boolean"},
        }, ["ref"]),
    },
    {
        "name": "vec",
        "description": "The embedding-recall tier (v2): action=info reports the asset_vecs table (models, coverage, the active model, the embedder in play); action=search runs a PURE vector search (embed the query, brute-force cosine, no FTS). Building is a batch operation — `ae vec build` on the CLI (the table is empty until then and the search tier reports 'no vectors').",
        "inputSchema": _schema({
            "action": {"type": "string", "enum": ["info", "search"]},
            "query": {"type": "string"},
            "k": {"type": "integer"},
            "model": {"type": "string"},
        }, ["action"]),
    },
]

TOOL_FUNCS = {}


def _tool_scan(conn, args):
    return scan_mod.scan(conn, roots=args.get("roots") or None,
                         rehash=bool(args.get("rehash")), limit=args.get("limit"),
                         reextract=bool(args.get("reextract")))


def _tool_search(conn, args):
    # Top level: the high-frequency surface. `filters`: the rarer one,
    # merged before the query (an unknown key errors instead of
    # silently returning the unfiltered page)
    keys = ("query", "kind", "tags", "media", "hero", "curated", "license",
            "publishable", "expand", "exact", "limit", "offset", "max_ms")
    kw = {k: args[k] for k in keys if k in args}
    if args.get("any"):
        kw["any_"] = True
    filters = args.get("filters")
    if filters is not None:
        if not isinstance(filters, dict):
            raise ValueError("filters must be an object")
        valid = set(_SEARCH_FILTER_KEYS)
        unknown = sorted(set(filters) - valid)
        if unknown:
            raise ValueError(
                f"unknown filters key(s): {', '.join(unknown)} — valid: "
                + ", ".join(sorted(valid)))
        kw.update({k: v for k, v in filters.items() if k in valid})
    # Subject = --tag subject:X convenience (same merge as the CLI;
    # subject may arrive top-level (legacy) or via filters)
    subj = args.get("subject") or kw.get("subject")
    if subj is not None:
        kw.pop("subject", None)
        if isinstance(subj, str):
            subj = [subj]
        kw["tags"] = list(kw.get("tags") or []) + [f"subject:{s}" for s in subj]
    # One shape for CLI --json and MCP — service.search_payload builds
    # it (search_response + db identity + ms + config warnings)
    return service.search_payload(conn, **kw)


def _tool_recommend(conn, args):
    kw = {k: args[k] for k in ("k", "model", "session", "project",
                               "exclude", "explore", "seed") if k in args}
    if kw.get("exclude") is not None and not isinstance(kw["exclude"], list):
        kw["exclude"] = [kw["exclude"]]
    # The `filters` object (the search tool's pattern) carries the
    # rarer recall params; the top-level high-frequency ones override
    filters: dict = dict(args.get("filters") or {})
    for key in ("kind", "tags", "media", "hero", "curated", "license",
                "publishable", "expand", "exact", "substring"):
        if args.get(key) not in (None, False, [], {}):
            filters[key] = args[key]
    if args.get("any"):
        filters["any_"] = True
    # The vec tier: the CLI dest is `vec`, the search param vec_k —
    # the filters dict carries it so the recommend EVENT records it
    if args.get("vec"):
        filters["vec_k"] = args["vec"]
    if args.get("vec_model"):
        filters["vec_model"] = args["vec_model"]
    if filters:
        kw["filters"] = filters
    if args.get("include_superseded"):
        kw["include_superseded"] = True
    if args.get("interleave") is not None:
        kw["interleave"] = bool(args["interleave"])
    return recommend_mod.recommend(conn, args["query"], **kw)


def _tool_doctor(conn, args):
    return service.doctor_payload(conn)


def _tool_vec(conn, args):
    from . import db as dbmod
    from . import vec as vec_mod
    action = args.get("action") or "info"
    if action == "info":
        return vec_mod.vec_info(conn)
    if action != "search":
        raise ValueError(f"unknown vec action: {action!r} (info|search)")
    query = args.get("query")
    if not query:
        raise ValueError("action=search requires query")
    model = args.get("model") or vec_mod.active_model(conn)
    if not model:
        return {"model": None, "query": query, "rows": [],
                "note": "no vectors built — ae vec build"}
    qv = vec_mod.embed_query(query)
    if qv is None:
        return {"model": model, "query": query, "rows": [],
                "note": "embedder unavailable (AE_VEC_PY / the model path)"}
    k = int(args.get("k") or 10)
    rows = []
    for aid, cos in vec_mod.cosine_top(conn, qv, k, model):
        path = dbmod.primary_path(conn, aid)
        rows.append({"asset_id": aid, "cos": cos, "path": path,
                     "name": os.path.basename(path or ""),
                     "tags": [t["name"] for t in dbmod.tags_of(conn, aid)]})
    return {"model": model, "query": query, "k": k, "rows": rows}


# The `filters` object's valid keys — the rarer half of the search
# surface (the top level keeps the high-frequency one)
_SEARCH_FILTER_KEYS = (
    "category", "tag_ns", "tag_not", "exclude_kind", "subtype", "topic",
    "project", "root", "status", "lifecycle", "rating_min", "min_bytes",
    "max_bytes", "has_dims", "substring", "diverse", "diverse_threshold",
    "diverse_stem", "subject", "min_width", "max_width", "min_height",
    "max_height", "orient", "era", "medium",
    # The vec tier (v2 recall) — the CLI dest is `vec` (PARITY_RENAME
    # maps it); the search param is vec_k
    "vec_k", "vec_model",
)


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
            allow_multiple=bool(args.get("allow_multiple", False)),
            test=bool(args.get("test", False)),
            synthetic=bool(args.get("synthetic", False)))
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
            # The event-level repair path
            if args.get("purpose") is None:
                raise ValueError("annotate --event needs purpose")
            return session_mod.annotate_event(
                conn, int(args["event"]), args["purpose"])
        test = (True if args.get("test") is not None
                and not args.get("no_test")
                else (False if args.get("no_test") else None))
        synthetic = (True if args.get("synthetic") is not None
                     and not args.get("no_synthetic")
                     else (False if args.get("no_synthetic") else None))
        if (args.get("purpose") is None and args.get("note") is None
                and test is None and synthetic is None):
            raise ValueError("annotate needs purpose, note, test and/or "
                             "synthetic")
        if session_mod.resolve(conn, ref) is None and ref is None:
            session_mod.resolve_or_open(conn)  # implicit open
        s = session_mod.annotate_session(
            conn, ref, purpose=args.get("purpose"), note=args.get("note"),
            test=test, synthetic=synthetic)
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

    if action == "export":
        if not args.get("for_train"):
            raise ValueError("action=export needs for_train=true")
        return recommend_mod.export_for_train(
            conn, out_path=args.get("out"), project=args.get("project"),
            since=args.get("since"), fmt=args.get("format") or "jsonl",
            include_unresolved=bool(args.get("include_unresolved")),
            session_cap=int(args.get("session_cap")
                           or recommend_mod.EXPORT_SESSION_CAP),
            include_synthetic=bool(args.get("include_synthetic")))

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
    v = dbmod.set_rating(conn, aid, args["rating"], args.get("note"))
    conn.commit()
    return {"asset_id": aid, "rating": v}


def _tool_relate(conn, args):
    src = search_mod.resolve_ref(conn, args["src"])
    dst = search_mod.resolve_ref(conn, args["dst"])
    if src is None or dst is None:
        raise ValueError("unresolved ref")
    sess = session_mod.resolve(conn)  # Mirrors _cmd_relate — a
    # mid-session relate is stamped source='session' and journaled
    # note/relate (the session identity the bare flag would lose).
    changed = relations_mod._write_relation(
        conn, src, dst, args["type"], "session" if sess else "manual",
        args.get("note"), validate=not args.get("force", False),
    )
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
        raise ValueError("--meta must be a JSON object")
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
    )  # Silent arg drops used to turn dry_run into a real write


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
    "recommend": _tool_recommend,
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
    "vec": _tool_vec,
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
        # 3 root cause: the JSON-RPC layer never checked arguments, so a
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