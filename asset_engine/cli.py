"""``ae`` — command-line interface (argparse; ``--json`` on every read command).

DB path resolution: ``--db`` > env ``AE_DB`` > ``data/assets.db``.
Ref resolution (``ae get``/``tag``/``rate``/``relate``/``annotate``/``works``/
``collections``): asset_id | sha256 | path (absolute, root-relative, or a
registered manifest id) — the primary location always wins.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sqlite3
import sys
import tempfile

from . import __version__
from . import adopt
from . import db as dbmod
from . import exporting as exporting_mod
from . import fetch as fetch_mod
from . import importer as importer_mod
from . import near as near_mod
from . import recommend as recommend_mod
from . import session as session_mod
from . import okf as okf_mod
from . import optimize as optimize_mod
from . import relations as relations_mod
from . import rules as rules_mod
from . import scan as scan_mod
from . import search as search_mod
from . import service
from . import sheet as sheet_mod
from . import sidecars as sidecars_mod

DEFAULT_DB = "data/assets.db"
_DB_SOURCE = "?"


def _config_db_problem(path: str) -> tuple[str | None, bool, int]:
    """A config db that exists but is WRONG is the trust
    incident — a manual `init --db ./t.db` from /tmp persisted a temp path
    and every command on the machine searched an empty db for two rounds.
    Returns (problem, hard, asset_count): hard = fall back to walk-up
    (missing, not our schema, or a temp db with 0 assets — the incident
    shape); soft = warn and keep (a temp db WITH assets is a real
    workspace; a non-temp empty db is a legitimate fresh init)."""
    if not os.path.exists(path):
        return "does not exist", True, 0
    real = os.path.realpath(path)
    in_tmp = False
    # tempfile.gettempdir() covers the Windows %TEMP% (a hardcoded Unix
    # list misses C:\Users\...\AppData\Local\Temp — CI caught it)
    for t in [t for t in (os.environ.get("TMPDIR"), tempfile.gettempdir(),
                          "/tmp", "/private/tmp", "/var/tmp",
                          "/var/folders") if t]:
        rt = os.path.realpath(t)
        if real == rt or real.startswith(rt + os.sep):
            in_tmp = True
            break
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                "AND name='roots'").fetchone():
                return "no roots table (not an asset-engine db)", True, 0
            n = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        return "not readable as sqlite", True, 0
    if in_tmp and n == 0:
        return "inside a temp directory with 0 assets", True, 0
    if in_tmp:
        return "inside a temp directory", False, n
    if n == 0:
        return "0 assets", False, 0
    return None, False, n


def _resolve_db(creating: bool) -> str:
    """--db > AE_DB > config (`db = path`, XDG-aware, validated) >
    walk-up repo root (pyproject.toml + data/assets.db). Without any of
    those, only `ae init` creates a DB (cwd-relative) — every other command
    errors instead of silently building an empty ./data/assets.db."""
    global _DB_SOURCE
    env = os.environ.get("AE_DB")
    if env:
        _DB_SOURCE = "AE_DB"
        return _require_db_exists(env, creating, "AE_DB")
    cdb, cfg = service.read_config_db()
    if cdb:
        problem, hard, n = _config_db_problem(cdb)
        if problem is None or not hard:
            if problem:
                print(f"ae: config db {cdb} — {problem} — if that is not the "
                      f"db you meant, run `ae doctor`", file=sys.stderr)
                # The soft warning also rides the STRUCTURED
                # output (agents read stdout/JSON, not stderr) — and when
                # the checkout DB is an order of magnitude larger, the
                # comparison names the trap outright
                service.IDENTITY.setdefault("warnings", []).append(
                    f"config db {cdb} — {problem} ({n} assets) — if that is "
                    f"not the db you meant, run `ae doctor`"
                    + _checkout_db_comparison(cdb, n))
            _DB_SOURCE = "config"
            return cdb
        print(f"ae: config db {cdb} — {problem}; falling back to walk-up",
              file=sys.stderr)
        service.IDENTITY.setdefault("warnings", []).append(
            f"config db {cdb} — {problem}; fell back to walk-up")
    d = os.path.abspath(os.getcwd())
    while True:
        if (os.path.exists(os.path.join(d, "pyproject.toml"))
                and os.path.exists(os.path.join(d, "data", "assets.db"))):
            _DB_SOURCE = "walk-up"
            return os.path.join(d, "data", "assets.db")
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    if creating:
        _DB_SOURCE = "default"
        return DEFAULT_DB
    # agent feedback ①: running `ae` from another project directory is the
    # normal case — name the exact command when the engine checkout is
    # identifiable (uv run --directory, or uv tool install for a global ae)
    hint = ""
    checkout = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.exists(os.path.join(checkout, "pyproject.toml")):
        hint = (f"\nhint: uv run --directory {checkout} ae <args> "
                f"(or `uv tool install -e {checkout}` for a global `ae`)")
    raise ValueError(
        "no database found — pass --db, set AE_DB, write "
        f"{cfg} (db = <path>), run from the engine "
        "repo, or `ae init --db <path>`" + hint)


def _checkout_db_comparison(cdb: str, n: int) -> str:
    """The shim knows the checkout DB — when the config points
    at a small temp DB and the checkout DB is >= 10x larger, say so."""
    checkout = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data", "assets.db")
    if not os.path.exists(checkout) or os.path.realpath(checkout) == os.path.realpath(cdb):
        return ""
    try:
        conn = sqlite3.connect(f"file:{checkout}?mode=ro", uri=True)
        try:
            m = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        return ""
    if m >= 10 * max(n, 1):
        return (f"; checkout db {checkout} has {m} assets — "
                f"pass --db or fix the config")
    return ""


def _require_db_exists(path: str, creating: bool, what: str) -> str:
    """: sqlite CREATES a missing file on connect
    — a typo'd `--db` or a stale `AE_DB` silently became an empty
    0-asset db with no warning (the 0-rows-incident family the config
    path already guards: missing/foreign/temp-with-0-assets fall back).
    Only `ae init` creates."""
    if not creating and not os.path.exists(path):
        raise ValueError(
            f"{what} {path} does not exist — only `ae init` creates a db "
            f"(ae init --db {path}, or point {what} at an existing one)")
    return path


def _db_path(args, creating: bool = False) -> str:
    if getattr(args, "db", None):
        global _DB_SOURCE
        _DB_SOURCE = "flag"
        return _require_db_exists(args.db, creating, "--db")
    return _resolve_db(creating)


def _open_db(args) -> dbmod.sqlite3.Connection:
    service.IDENTITY["warnings"] = []   # BEFORE resolution — _resolve_db appends
    path = _db_path(args, creating=getattr(args, "command", None) == "init")
    service.IDENTITY["db_path"] = path
    service.IDENTITY["db_source"] = _DB_SOURCE
    conn = dbmod.init_db(path)
    service.IDENTITY["conn"] = conn
    return conn


# ------------------------------------------------------------------ output helpers

def _table(rows: list[dict], columns: list[str]) -> str:
    if not rows:
        return "(no rows)"
    str_rows = [[str(r.get(c, "") if r.get(c) is not None else "") for c in columns] for r in rows]
    widths = [
        max(len(c), *(len(row[i]) for row in str_rows)) for i, c in enumerate(columns)
    ]
    lines = ["  ".join(c.ljust(widths[i]) for i, c in enumerate(columns)).rstrip()]
    lines.append("  ".join("-" * w for w in widths))
    for row in str_rows:
        lines.append("  ".join(v.ljust(widths[i]) for i, v in enumerate(row)).rstrip())
    return "\n".join(lines)


def _short_path(path: str, width: int = 68) -> str:
    if len(path) <= width:
        return path
    return "…" + path[-(width - 1):]


def _out(args, obj, table: str | None = None) -> None:
    if getattr(args, "json", False) and isinstance(obj, dict):
        # Db identity on every --json payload; the
        # config-db warnings ride along (agents read JSON, not stderr)
        obj.setdefault("db_path", service.IDENTITY.get("db_path"))
        w = service.IDENTITY.get("warnings")
        if w:
            obj.setdefault("warnings", list(w))
        if "assets" not in obj:
            conn = service.IDENTITY.get("conn")
            if conn is not None:
                try:
                    obj["assets"] = conn.execute(
                        "SELECT COUNT(*) FROM assets").fetchone()[0]
                except sqlite3.Error:
                    pass
    if getattr(args, "json", False):
        print(json.dumps(obj, ensure_ascii=False, indent=1, default=str))
    else:
        print(table if table is not None else json.dumps(obj, ensure_ascii=False, indent=1, default=str))


def _require_ref(conn, ref) -> int:
    aid = search_mod.resolve_ref(conn, ref)
    if aid is None:
        raise ValueError(f"unresolved ref: {ref}")
    return aid


# ------------------------------------------------------------------ dispatch

def _save_db_config(dbp: str) -> tuple[str | None, str | None]:
    """Persist the DB path so any directory resolves it (the
    no-database error names this file). Replaces/adds the `db = …` line,
    keeps the rest of the config. Returns (config path, previous db path
    when it CHANGED: a silent overwrite is how the temp-db
    incident spread; the caller names old → new)."""
    cfg = service.config_path()
    old, _ = service.read_config_db()
    try:
        os.makedirs(os.path.dirname(cfg), exist_ok=True)
        # Store an ABSOLUTE path — a relative `db = ./x.db` silently
        # re-resolves against whatever cwd the next command runs from.
        dbp = os.path.abspath(os.path.expanduser(dbp))
        lines: list[str] = []
        seen = False
        if os.path.exists(cfg):
            with open(cfg, encoding="utf-8") as f:
                for line in f:
                    if line.strip().startswith("db") and "=" in line:
                        lines.append(f"db = {dbp}\n")
                        seen = True
                    else:
                        lines.append(line)
        if not seen:
            lines.append(f"db = {dbp}\n")
        with open(cfg, "w", encoding="utf-8") as f:
            f.writelines(lines)
        changed = old if (old and old != dbp) else None
        return cfg, changed
    except OSError:
        return None, None


def _cmd_init(conn, args) -> int:
    # _open_db already resolved with creating=True (a bare `ae init` in an
    # empty dir must not re-resolve and raise "no database found")
    dbp = service.IDENTITY.get("db_path") or _db_path(args)
    saved = None
    changed = None
    if not getattr(args, "no_save_config", False):
        saved, changed = _save_db_config(dbp)
        if changed:
            # Name the overwrite — old → new
            print(f"ae: config db {changed} → {dbp}", file=sys.stderr)
    _out(args, {"db": dbp, "db_version": dbmod.db_version(conn),
                "schema_version": dbmod.SCHEMA_VERSION, "config_saved": saved,
                "config_changed_from": changed})
    return 0


def _cmd_root(conn, args) -> int:
    if args.root_command == "add":
        r = conn.execute("SELECT root_id FROM roots WHERE name=?", (args.name,)).fetchone()
        if r:
            conn.execute("UPDATE roots SET path=?, label=COALESCE(label,?) WHERE root_id=?",
                         (args.path, args.path, r["root_id"]))
            rid = r["root_id"]
        else:
            # Same path under two roots doubles every scan
            dup = conn.execute("SELECT root_id, name FROM roots WHERE path=?",
                               (args.path,)).fetchone()
            if dup is not None:
                raise ValueError(
                    f"path already registered as root {dup['name']!r} "
                    f"(root_id={dup['root_id']}) — remove it first or reuse the name")
            rid = conn.execute(
                "INSERT INTO roots(name, path, label) VALUES(?,?,?)",
                (args.name, args.path, args.path),
            ).lastrowid
        conn.commit()
        _out(args, {"root_id": rid, "name": args.name, "path": args.path})
    elif args.root_command == "list":
        rows = [dict(r) for r in conn.execute("SELECT * FROM roots ORDER BY root_id")]
        _out(args, rows, _table(rows, ["root_id", "name", "path", "registered_at"]))
    elif args.root_command == "remove":
        r = conn.execute("SELECT * FROM roots WHERE name=?", (args.name,)).fetchone()
        if r is None:
            raise ValueError(f"unknown root: {args.name}")
        n = conn.execute(
            "SELECT COUNT(*) FROM locations WHERE root_id=?", (r["root_id"],)
        ).fetchone()[0]
        if n and not args.force:
            raise ValueError(
                f"root {args.name!r} has {n} location(s) — pass --force to detach "
                f"(assets stay; re-add the root and rescan to relink)")
        detached = 0
        if args.force:
            # Clear locations + scan_state so the next scan re-hashes and
            # re-inserts locations under the (new) root_id — no permanent
            # rootless rows.
            conn.execute("DELETE FROM locations WHERE root_id=?", (r["root_id"],))
            conn.execute("DELETE FROM scan_state WHERE root_id=?", (r["root_id"],))
            detached = n
        else:
            conn.execute(
                "UPDATE scan_state SET root_id=NULL WHERE root_id=?", (r["root_id"],)
            )
        conn.execute("UPDATE works SET root_id=NULL WHERE root_id=?", (r["root_id"],))
        conn.execute("DELETE FROM roots WHERE root_id=?", (r["root_id"],))
        conn.commit()
        _out(args, {"removed": args.name, "detached_locations": detached})
    return 0


def _cmd_scan(conn, args) -> int:
    def progress(s):
        print(
            f"scan: {s['scanned']} files, {s['hashed']} hashed, {s['new']} new, "
            f"{s['updated']} locations, {s['unchanged']} unchanged",
            file=sys.stderr,
        )

    summary = scan_mod.scan(
        conn,
        roots=args.roots or None,
        rehash=args.rehash,
        limit=args.limit,
        progress_every=5000,
        progress_cb=None if args.json else progress,
        reextract=args.reextract,
    )
    if summary.get("incomplete_roots"):
        print("scan: missing checks skipped for " + ", ".join(summary["incomplete_roots"]),
              file=sys.stderr)
    # Review §4.7: a session-level note, never deposit events — resolution
    # stays extract-only, and "when did this batch of assets arrive" stays
    # queryable
    recommend_mod.record_view_event(conn, "scan", {
        "roots": args.roots or None,
        "scanned": summary.get("scanned"), "new": summary.get("new"),
        "updated": summary.get("updated"),
        "unchanged": summary.get("unchanged"),
        "missing": summary.get("missing")})
    _out(args, summary,
         _table([summary], ["scanned", "hashed", "new", "updated", "unchanged",
                            "missing", "unreadable", "superseded", "roots"]))
    return 0


def _cmd_adopt_manifest(conn, args) -> int:
    result = adopt.adopt_manifest(conn, args.path)
    _out(args, result)
    return 0


def _cmd_adopt_listscan(conn, args) -> int:
    result = adopt.adopt_listscan(conn, args.path, root=args.root)
    _out(args, result)
    return 0


def _cmd_infer_relations(conn, args) -> int:
    result = relations_mod.infer_relations(conn, rule=args.rule, dry_run=args.dry_run)
    _out(args, result)
    return 0


def _search_kwargs(args) -> dict:
    """The full filter surface from any args namespace carrying the
    search parser's dests: `ae sheet` and `ae search` share
    one surface (sheet used to take query/category/kind/limit only, so
    `sheet --query` mixed docs into the contact sheet while `search
    --query` did not)."""
    tags = list(getattr(args, "tags", None) or [])
    # : --subject = --tag subject:X convenience
    for s in (getattr(args, "subject", None) or []):
        tags.append(f"subject:{s}")
    return dict(
        query=getattr(args, "query", None),
        tags=tags or None,
        tag_ns=getattr(args, "tag_ns", None),
        tag_not=getattr(args, "tag_not", None),
        category=getattr(args, "category", None),
        kind=getattr(args, "kind", None),
        subtype=getattr(args, "subtype", None),
        topic=getattr(args, "topic", None),
        project=getattr(args, "project", None),
        root=getattr(args, "root", None),
        license=getattr(args, "license", None),
        status=getattr(args, "status", None),
        lifecycle=getattr(args, "lifecycle", None),
        rating_min=getattr(args, "rating_min", None),
        min_bytes=getattr(args, "min_bytes", None),
        max_bytes=getattr(args, "max_bytes", None),
        max_ms=getattr(args, "max_ms", None),
        any_=getattr(args, "any", False),
        has_dims=getattr(args, "has_dims", False),
        publishable=getattr(args, "publishable", False),
        exclude_kind=getattr(args, "exclude_kind", None),
        media=getattr(args, "media", False),
        hero=getattr(args, "hero", False),
        curated=getattr(args, "curated", False),
        substring=getattr(args, "substring", False),
        expand=getattr(args, "expand", False),
        exact=getattr(args, "exact", False),
        diverse=getattr(args, "diverse", False),
        diverse_threshold=getattr(args, "diverse_threshold", 5),
        diverse_stem=getattr(args, "diverse_stem", False),
        min_width=getattr(args, "min_width", None),
        max_width=getattr(args, "max_width", None),
        min_height=getattr(args, "min_height", None),
        max_height=getattr(args, "max_height", None),
        orient=getattr(args, "orient", None),
        era=getattr(args, "era", None),
        medium=getattr(args, "medium", None),
        vec_k=getattr(args, "vec", 0),
        vec_model=getattr(args, "vec_model", None),
    )


def _cmd_search(conn, args) -> int:
    # search_payload: the one response shape for both surfaces
    # (search_response + db identity + ms + config warnings)
    resp = service.search_payload(
        conn, limit=args.limit, offset=args.offset, **_search_kwargs(args))
    if args.sheet:
        # : search + contact sheet in one step
        sres = sheet_mod.make_sheet(
            sheet_mod.items_from_rows(resp["rows"], conn), args.sheet,
            cols=args.cols, thumb=args.thumb)
        resp["sheet"] = sres
    rows = resp["rows"]
    if args.json:
        # One shape for CLI --json and MCP search — {rows, hints,
        # media_hits} (full field set per row; `ae path <id>` full path)
        _out(args, resp)
        return 0
    # Basename + tags(+N) — the left-truncated path + first-4-tags
    # table made agents misread well-tagged photos as untagged
    table_rows = []
    for r in rows:
        tags_ = r.get("tags", [])
        tstr = ",".join(tags_[:3]) + (f"(+{len(tags_) - 3})" if len(tags_) > 3 else "")
        table_rows.append({
            "id": r["asset_id"],
            "kind": r.get("kind") or "",
            "category": r.get("category") or "",
            "name": os.path.basename(r.get("path") or ""),
            "tags": tstr,
            "score": r.get("score"),
        })
    table = _table(table_rows, ["id", "kind", "category", "name", "tags", "score"])
    for h in resp.get("hints", []):
        table += f"\nhint: {h}"
    if args.sheet:
        table += (f"\nsheet: {resp['sheet']['out']} "
                  f"({resp['sheet']['cells']} cells, "
                  f"{resp['sheet']['placeholder_cells']} placeholders)")
    print(table)
    return 0


def _cmd_vec(conn, args) -> int:
    """The embedding-recall tier's maintenance surface: build (the
    batch embed), info (the table), search (pure vector search — the
    diagnostic shape: no FTS in the loop)."""
    from . import vec as vec_mod
    act = args.vec_command
    if act == "build":
        def progress(b, t):
            if not args.json:
                print(f"\r  {b}/{t}", end="", flush=True)
        out = vec_mod.build(conn, model=args.model, limit=args.limit,
                            rebuild=args.rebuild, prune=args.prune,
                            batch=args.batch, max_len=args.max_len,
                            text_chars=args.text_chars, timeout=args.timeout,
                            progress=progress)
        if not args.json:
            print()
        if args.json:
            _out(args, out)
            return 0
        print(f"vec build  {out['model']}  dim {out['dim']}  "
              f"built {out['built']}  (already {out['already']}, "
              f"pruned {out['pruned']})  {out['ms'] / 1000:.1f}s  "
              f"loads {out['loads']}")
        return 0
    if act == "info":
        out = vec_mod.vec_info(conn)
        if args.json:
            _out(args, out)
            return 0
        if not out["models"]:
            print("vec  (empty — ae vec build populates the recall tier)")
            return 0
        print(f"vec  active {out['active']}  ({out['embedded']}/"
              f"{out['assets']} assets, {out['coverage_pct']}%)  "
              f"embedder {out.get('dir') or '?'}  "
              f"text_ver {out.get('text_ver') or '?'}"
              + (f"  rev {out['embedder_rev']}" if out.get("embedder_rev") else ""))
        for m in out["models"]:
            mark = "*" if m["model"] == out["active"] else " "
            print(f" {mark} {m['model']:<16} {m['assets']:>7} assets  "
                  f"{m['dim']}d  {m['mb']} MB  "
                  f"text_ver {m.get('text_ver') or '?'}  "
                  f"rev {m.get('embedder_rev') or '?'}  "
                  f"len {m.get('max_len') or '?'}  latest {m['latest']}"
                  + (f"  STALE {m['stale']} — rebuild with --rebuild"
                     if m.get("stale") else ""))
        comp = out.get("composition") or {}
        if comp:
            print(f"      embedded text (median over {comp['sample']} "
                  f"assets): path {comp['path_chars_med']} chars, "
                  f"tags {comp['tags_chars_med']}, desc "
                  f"{comp['desc_chars_med']} "
                  f"({comp['with_desc_pct']}% have one)")
        return 0
    # search
    model = args.model or vec_mod.active_model(conn)
    if not model:
        print("no vectors built — ae vec build")
        return 0
    qv = vec_mod.embed_query(args.query)
    if qv is None:
        print(f"embedder unavailable (model {model}) — AE_VEC_PY / "
              f"AE_VEC_MODEL_PATH / the model venv")
        return 1
    rows = vec_mod.cosine_top(conn, qv, args.k, model)
    if args.json:
        _out(args, {"model": model, "query": args.query, "k": args.k,
                    "rows": [{"asset_id": i, "cos": c} for i, c in rows]})
        return 0
    print(f"model {model}  query {args.query!r}  k {args.k}")
    from . import db as dbmod
    for i, c in rows:
        path = dbmod.primary_path(conn, i)
        print(f"  {c:.4f}  {i:>6}  {path}")
    return 0


def _cmd_recommend(conn, args) -> int:
    """The ladder's call surface: engine recall → R0 → house render →
    letter readout (when routed) → recommend event (when a session is
    open). The table prints the served order; letters ride the event's
    cand_order (seeded shuffle — position-bias control)."""
    query = args.query if args.query is not None else args.query_pos
    filters: dict = {}
    for key in ("kind", "tags", "media", "hero", "curated", "license",
                "publishable", "expand", "exact", "substring"):
        v = getattr(args, key, None)
        if v not in (None, False, [], {}):
            filters[key] = v
    if getattr(args, "any", False):
        filters["any_"] = True
    # The vec tier rides the filters dict — the recommend EVENT records
    # which calls used vector recall (the training provenance)
    if getattr(args, "vec", 0):
        filters["vec_k"] = args.vec
    if getattr(args, "vec_model", None):
        filters["vec_model"] = args.vec_model
    out = recommend_mod.recommend(
        conn, query, k=args.k, model=args.model,
        session=args.session, project=args.project,
        exclude=args.exclude, explore=args.explore, seed=args.seed,
        filters=filters or None,
        include_superseded=args.include_superseded,
        interleave=True if args.interleave else None)
    if args.json:
        _out(args, out)
        return 0
    print(f"route     {out['model']}  ({out['reason']})")
    print(f"event     {out['event_id'] or '(no session — not journaled)'}"
          f"   seed {out['seed']}   profile {out['profile_src']}"
          f"   ms {out['ms']}"
          + (f"   tokens {out['tokens']}" if out.get("tokens") else "")
          + (f"   arm {out['arm']}" if out.get("arm") != "treatment" else ""))
    if out.get("none_probability") is not None:
        cc = out.get("chance_corrected")
        print(f"none      {out['none_probability']:.3f}"
              + ("  [abstain-raw]" if out.get("abstain_raw") else "")
              + (f"   p_max {out['p_max']:.3f}  cc {cc:.3f}"
                 if out.get("p_max") is not None and cc is not None else ""))
    rows = []
    for r in out["rows"]:
        rows.append({"#": r["rank"], "letter": r["letter"],
                     "id": r["asset_id"], "kind": r.get("kind") or "",
                     "name": (r.get("name") or "")[:36],
                     "r0": r.get("r0"), "p": r.get("p"),
                     "why": ",".join((r.get("why") or [])[:2])})
    print(_table(rows, ["#", "letter", "id", "kind", "name", "r0", "p",
                        "why"]))
    for h in out.get("hints", []):
        print(f"hint: {h}")
    return 0


def _cmd_model(conn, args) -> int:
    """The ladder's model state: discovery, the letter-id pin, the
    router's decision and the counters behind it."""
    rs = service.recommend_state(conn)
    if args.json:
        _out(args, rs)
        return 0
    md = rs.get("model_dir")
    print(f"model     {md or '(none)'}"
          + ("  [installed]" if rs.get("installed") else "  [not found]")
          + (f"  ({rs.get('source')})" if rs.get("source") else ""))
    print(f"kernel    {rs.get('kernel') or '(none)'}"
          f"   venv {recommend_mod.venv_python() or '(none)'}"
          f"   server {rs.get('server') or '(none)'}")
    print(f"letters   {'pinned (26)' if rs.get('letter_ids_pinned') else 'UNPINNED'}"
          f"   render_ver {rs.get('render_ver')}")
    rt = rs.get("route") or {}
    c = rs.get("counts") or {}
    print(f"route     {rt.get('model', '?')} ({rt.get('reason', '?')})"
          f"   resolved {c.get('resolved', 0)}/{recommend_mod.TRAIN_MIN}"
          f"   shared {c.get('shared', 0)}")
    return 0


def _cmd_doctor(conn, args) -> int:
    """One command that answers "which db am I in, is it
    healthy, and what does the environment look like" — the incident a
    manual `init --db ./t.db` from /tmp persisted and every command on
    the machine searched an empty db for two rounds."""
    out = service.doctor_payload(conn)
    if args.json:
        _out(args, out)
        return 0
    cfgp = out["config"]["path"]
    print(f"db        {out['db_path']}  (source: {out['db_source']})")
    print(f"schema    v{out['schema_version']}   assets {out['assets']}   "
          f"locations {out['locations']}")
    print(f"curated   {out['curated']}"
          + (f" ({out['curated_coverage_pct']}%)" if out["assets"] else ""))
    print(f"roots     {len(out['roots'])}   last_seen {out['last_seen']}")
    print(f"fts drift {json.dumps(out['fts_drift'], ensure_ascii=False)[:120]}")
    print(f"config    {cfgp}"
          + ("  [exists]" if out["config"]["exists"] else "  [missing]"))
    if out["config"]["content"]:
        for line in out["config"]["content"].splitlines():
            print(f"          {line}")
    print(f"shim      {out['shim']['ae_on_path'] or '(not on PATH)'}")
    v = out.get("vocabulary") or {}
    print(f"vocab     {v.get('terms_total', 0)} terms "
          f"({len(v.get('dead_terms') or [])} dead)"
          f"   topics {v.get('topics_total', 0)} "
          f"({len(v.get('zero_topics') or [])} zero-hit)"
          + (f"   profile {v['profile']}" if v.get("profile") else ""))
    sj = out.get("session") or {}
    print(f"session   {sj.get('sessions', 0)} sessions ({sj.get('open', 0)} open)"
          f"  {sj.get('events', 0)} events"
          + (f"  active {sj['active']}" if sj.get("active") else "")
          + "   [resolution: explicit > AE_SESSION > newest open]")
    rs = out.get("recommend") or {}
    rt = rs.get("route") or {}
    rc = rs.get("counts") or {}
    print(f"route     {rt.get('model', '?')} ({rt.get('reason', '?')})"
          f"   model {rs.get('model_dir') or '(none)'}"
          + ("  [pinned]" if rs.get("letter_ids_pinned") else "")
          + f"   resolved {rc.get('resolved', 0)}/{recommend_mod.TRAIN_MIN}")
    cov = out.get("coverage") or {}
    if cov.get("moments"):
        slate = (f"   slate {cov['coverage_slate_pct']}%"
                 if cov.get("coverage_slate_pct") is not None else "")
        test = (f"   test sessions excluded: {cov['excluded_test_sessions']}"
                if cov.get("excluded_test_sessions") else "")
        print(f"coverage  {cov['covered']}/{cov['acceptances']} acceptances "
              f"in the top-{cov['cap']} recall ({cov['coverage_pct']}%)"
              + slate + test
              + f" over {cov['moments']} moment(s), {cov['zero_moments']} zero")
    vec = out.get("vec") or {}
    if vec.get("error"):
        print(f"vec       (error: {vec['error']})")
    elif vec.get("models"):
        m = next((x for x in vec["models"] if x["model"] == vec.get("active")),
                 vec["models"][0])
        stale = (f"   STALE {m['stale']} rows — ae vec build --rebuild"
                 if m.get("stale") else "")
        print(f"vec       {vec['embedded']}/{vec['assets']} embedded "
              f"({m['model']}, {m['dim']}d, {m['mb']} MB, "
              f"text_ver {m.get('text_ver') or '?'}, "
              f"source {vec.get('dir') or '?'})" + stale
              + (f"   {len(vec['models'])} models" if len(vec["models"]) > 1 else ""))
    elif vec:
        print("vec       (empty — ae vec build populates the recall tier)")
    jh = out.get("journal_hygiene") or {}
    if jh:
        print(f"journal   {jh.get('events', 0)} events, oldest "
              f"{jh.get('oldest') or '-'}   test sessions "
              f"{jh.get('test_sessions', 0)}   synthetic "
              f"{jh.get('synthetic_sessions', 0)}   abs-path events "
              f"{jh.get('abs_path_events', 0)}   no-op scans "
              f"{jh.get('noop_scans', 0)}   over-cap sessions "
              f"{jh.get('over_cap_sessions', 0)}")
    for c in out.get("db_candidates") or []:
        print(f"db cand   {c['source']:8} {c['path']}  ({c['assets']} assets)")
    return 0


def _cmd_journal(conn, args) -> int:
    """The journal's maintenance surface — retention (review §4.1)."""
    act = args.journal_command
    if act == "purge":
        r = recommend_mod.purge_journal(conn, before=args.before,
                                        project=args.project,
                                        dry_run=args.dry_run)
        _out(args, r)
        return 0
    raise ValueError(f"unknown journal command: {act}")


def _cmd_session(conn, args) -> int:
    """The session journal — what moved, when, why."""
    act = args.session_command
    if act == "open":
        # 2 duplicate-project guard + the exit-2 convention: ValueError flows
        # straight to main()'s exit-2 convention
        s = session_mod.open_session(
            conn, project=args.project, harness=args.harness,
            harness_session_id=args.harness_session_id,
            purpose=args.purpose, allow_multiple=args.allow_multiple,
            test=getattr(args, "test", False),
            synthetic=getattr(args, "synthetic", False))
        _out(args, s)
        return 0
    if act == "note":
        pos = args.text or []
        if len(pos) >= 2 and session_mod._fetch(conn, pos[0]) is not None:
            ref, text = pos[0], " ".join(pos[1:])
        elif pos:
            ref, text = None, " ".join(pos)
        else:
            raise ValueError("usage: ae session note [<session>] <text>")
        s = session_mod.note_session(conn, ref, text)
        _out(args, s)
        return 0
    if act == "close":
        s = session_mod.close_session(conn, args.session)
        if s is None:
            raise ValueError(f"no such session: {args.session}")
        _out(args, s)
        return 0
    if act == "annotate":
        if args.event is not None:
            # The event-level repair path
            if args.purpose is None:
                raise ValueError("annotate --event needs --purpose")
            s = session_mod.annotate_event(conn, args.event, args.purpose)
            _out(args, s)
            return 0
        test = (True if getattr(args, "test", None)
                else (False if getattr(args, "no_test", None) else None))
        synthetic = (True if getattr(args, "synthetic", None)
                     else (False
                           if getattr(args, "no_synthetic", None)
                           else None))
        if (args.purpose is None and args.note is None and test is None
                and synthetic is None):
            raise ValueError("annotate needs --purpose, --note, --test "
                             "and/or --synthetic")
        if session_mod.resolve(conn, args.session) is None:
            if args.session is None:
                session_mod.resolve_or_open(conn)  # implicit open
            else:
                raise ValueError(f"no such session: {args.session}")
        s = session_mod.annotate_session(
            conn, args.session, purpose=args.purpose, note=args.note,
            test=test, synthetic=synthetic)
        _out(args, s)
        return 0
    if act == "list":
        rows = session_mod.list_sessions(
            conn, project=args.project, since=args.since, status=args.status)
        if args.json:
            _out(args, {"sessions": rows})
            return 0
        print(f"{'uid':14}  {'status':6}  {'opened':20}  {'dep':>3} {'ext':>3} "
              f"{'note':>4}  project / purpose")
        for s in rows:
            print(f"{s['session_uid']:14}  {s['status']:6}  {s['opened_at']:20}  "
                  f"{s.get('deposit', 0):>3} {s.get('extract', 0):>3} "
                  f"{s.get('note', 0):>4}  "
                  f"{_short_path(s.get('project') or '', 40)} / "
                  f"{(s.get('purpose') or '')[:48]}")
        return 0
    if act in ("show", "assets"):
        if act == "show":
            data = session_mod.show(conn, args.session,
                                    include_reads=args.all)
        else:
            data = session_mod.session_assets(conn, args.session)
        if data is None:
            raise ValueError(f"no such session: {args.session}")
        if args.json:
            _out(args, data)
            return 0
        s = data["session"]
        print(f"session {s['session_uid']}  [{s['status']}]")
        print(f"project {s.get('project') or ''}")
        if s.get("harness"):
            print(f"harness {s['harness']}  {s.get('harness_session_id') or ''}")
        print(f"purpose {s.get('purpose') or '(none — ae session gaps)'}")
        print(f"opened  {s['opened_at']}"
              + (f"   closed {s['closed_at']}" if s.get("closed_at") else ""))
        print(f"events  {s.get('deposit', 0)} deposit, {s.get('extract', 0)} "
              f"extract, {s.get('read', 0)} read, {s.get('note', 0)} note")
        if act == "show":
            for e in data["events"]:
                bits = [f"[{e['created_at']}]", e["kind"] + (f"/{e['op']}" if e["op"] else "")]
                if e.get("asset"):
                    bits.append(e["asset"])
                if e.get("tags"):
                    bits.append(f"tags: {', '.join(e['tags'][:6])}")
                if e.get("resolution"):
                    r = e["resolution"]
                    acc = ",".join(str(a) for a in r["accepted"][:6]) or "—"
                    bits.append(f"res {r['status']} [{acc}]")
                if e.get("purpose_note"):
                    bits.append(f"— {e['purpose_note']}")
                print("  " + "  ".join(bits))
        else:
            for a in data["assets"]:
                direction = ("dep" if a["deposited"] else "") + \
                            ("+ext" if a["extracted"] else "")
                dims = (f"{a['width']}x{a['height']}"
                        if a["width"] and a["height"] else "")
                print(f"  {a['asset_id']:>6}  {a['asset'][:36]:36}  "
                      f"{a['ext'] or '':6} {dims:12} {direction:6} "
                      f"{', '.join(a['tags_snapshot'][:5])}")
            return 0
        if not args.all and s.get("read"):
            print(f"  ({s['read']} read event(s) hidden — --all to show)")
        return 0
    if act == "touched":
        data = session_mod.touched(conn, args.ref)
        if data is None:
            raise ValueError(f"unresolved ref: {args.ref}")
        if args.json:
            _out(args, data)
            return 0
        print(f"asset {data['asset_id']}  {data['asset']}")
        for e in data["events"]:
            print(f"  [{e['created_at']}] {e['kind']}/{e['op'] or '-'}  "
                  f"session {e['session_uid']} ({e['project'] or ''})  "
                  f"purpose: {e['session_purpose'] or '(none)'}"
                  + (f"  — {e['purpose_note']}" if e.get("purpose_note") else ""))
        return 0
    if act == "export":
        # §1.6 — the training-data builder over resolved recommend events
        if not args.for_train:
            raise ValueError(
                "usage: ae session export --for-train "
                "[--out PATH] [--format jsonl|startlux]")
        data = recommend_mod.export_for_train(
            conn, out_path=args.out, project=args.project,
            since=args.since, fmt=args.format,
            include_unresolved=bool(args.include_unresolved),
            session_cap=args.cap,
            include_synthetic=bool(args.include_synthetic))
        if args.json:
            _out(args, data)
            return 0
        print(f"exported {data['events']} recommend event(s): "
              f"{data['accepted']} accepted / {data['miss']} miss / "
              f"{data['superseded']} superseded"
              + (f"   ({data['skipped_unresolved']} unresolved skipped)"
                 if data.get("skipped_unresolved") else "")
              + (f"   -> {data['out']}" if data.get("out")
                 else "  (stdout)"))
        return 0
    if act == "find":
        rows = session_mod.find(conn, args.text)
        if args.json:
            _out(args, {"matches": rows})
            return 0
        print(f"{len(rows)} session(s) matching {args.text!r}")
        for s in rows:
            print(f"  {s['session_uid']}  [{s['status']}]  {s['opened_at']}  "
                  f"{s.get('note_matches', 0)} note match(es)  "
                  f"{_short_path(s.get('project') or '', 40)} / "
                  f"{(s.get('purpose') or '')[:48]}")
        return 0

    # gaps
    data = session_mod.gaps(conn, project=args.project, since=args.since)
    if args.json:
        _out(args, data)
        return 0
    print(f"{len(data['sessions'])} session(s) without purpose, "
          f"{data['events_without_purpose']} deposit/extract event(s) "
          f"without purpose_note")
    for s in data["sessions"]:
        print(f"  {s['session_uid']}  [{s['status']}]  {s['opened_at']}  "
              f"{s.get('deposit', 0)}dep/{s.get('extract', 0)}ext/"
              f"{s.get('note', 0)}note  {_short_path(s.get('project') or '', 44)}")
    # The event DETAIL — gaps you can repair, not just count
    for e in data["events"]:
        print(f"  event {e['event_id']}  {e['kind']}/{e['op'] or '-'}  "
              f"{e.get('asset') or ''}  session {e['session_uid']}  "
              f"{e['created_at']}  {_short_path(e.get('project') or '', 36)}")
        print(f"    repair: ae session annotate --event {e['event_id']} "
              f"--purpose \"…\"")
    return 0


def _cmd_fetch(conn, args) -> int:
    """: the optional external adapter —
    Commons search → download (cache) → import with rights/provenance."""
    result = fetch_mod.fetch(
        conn, args.query, source=args.source, limit=args.limit,
        width=args.width, out_dir=args.out, cache_dir=args.cache,
        license_=args.license, credit=args.credit, role=args.role,
        work_id=args.work, root=args.root, purpose=args.purpose,
        session=args.session, allow_closed=args.allow_closed)
    _out(args, result)
    return 0


def _cmd_get(conn, args) -> int:
    bundle = search_mod.asset_bundle(conn, args.ref)
    if bundle is None:
        raise ValueError(f"unresolved ref: {args.ref}")
    if getattr(args, "json", False):
        print(json.dumps(bundle, ensure_ascii=False, indent=1, default=str))
        return 0
    a = bundle
    print(f"asset {a['asset_id']}  {a['sha256']}")
    facets = " ".join(
        f"{k}={a[k]}" for k in ("category", "kind", "subtype", "topic", "project") if a.get(k)
    )
    dims = " ".join(
        f"{k}={a[k]}" for k in ("width", "height", "duration_ms", "bytes") if a.get(k) is not None
    )
    print(f"  facets: {facets}")
    print(f"  state:  status={a['status']} lifecycle={a['lifecycle']} rating={a['rating']} {dims}")
    print("  locations:")
    for loc in a["locations"]:
        mark = "P" if loc["is_primary"] else " "
        note = f"  note={loc['note']}" if loc["note"] else ""
        print(f"    [{mark}] {loc['path']}  (root={loc['root']}){note}")
    if a["tags"]:
        print("  tags:")
        for t in a["tags"]:
            print(f"    {t['name']}  ({t['source']})")
    if a["relations"]:
        print("  relations:")
        for r in a["relations"]:
            if r["direction"] == "out":
                tgt = r["target"]
                print(f"    out {r['type']} -> {tgt['asset_id']} {_short_path(tgt['path'] or '', 50)}")
            else:
                src = r["source"]
                print(f"    in  {r['type']} <- {src['asset_id']} {_short_path(src['path'] or '', 50)}")
    if a["works"]:
        print("  works:")
        for w in a["works"]:
            print(f"    {w['work_id']} {w['title']} ({w['kind']}, role={w['role']}, status={w['status']})")
    if a["rights"]:
        rt = a["rights"]
        print(f"  rights: license={rt['license']} credit={rt['credit']} "
              f"attribution={rt['attribution_required']} publishable={rt['publishable']}")
    if a["provenance"]:
        print("  provenance:")
        for p in a["provenance"]:
            print(f"    {p['source_path']}  (root={p['source_root']} by={p['harvested_by']} "
                  f"at={p['harvested_at']})")
    if a["text"]:
        t = a["text"]
        print(f"  text ({t['kind']}, {t['chars']} chars, truncated={t['truncated']}):")
        print(f"    {t['head']}")
    if a.get("meta"):
        print(f"  meta: {json.dumps(a['meta'], ensure_ascii=False)}")
    return 0


def _cmd_tags(conn, args) -> int:
    if args.asset:
        aid = _require_ref(conn, args.asset)
        rows = dbmod.tags_of(conn, aid)
        _out(args, {"asset_id": aid, "tags": rows})
        return 0
    sql = """SELECT t.tag_id, t.name, t.namespace, t.description, COUNT(at.asset_id) AS n
               FROM tags t LEFT JOIN asset_tags at ON at.tag_id=t.tag_id"""
    conds, params = [], []
    if args.namespace:
        conds.append("t.namespace=?")
        params.append(args.namespace)
    if args.query:
        q = search_mod.like_escape(args.query)  # Escape %/_/\
        conds.append("(t.name LIKE ? ESCAPE '\\' OR t.norm LIKE ? ESCAPE '\\')")
        params += [f"%{q}%", f"%{q}%"]
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " GROUP BY t.tag_id ORDER BY t.namespace, t.name"
    if args.limit:                      # 3,516 tags is a lot
        sql += " LIMIT ?"               # of output without one
        params.append(args.limit)
    rows = [dict(r) for r in conn.execute(sql, params)]
    _out(args, rows, _table(rows, ["tag_id", "name", "namespace", "n"]))
    return 0


def _cmd_tag(conn, args) -> int:
    if args.tag_command == "bulk":
        # The batch entry — importer.tag_bulk_file (shared with
        # the MCP tag tool)
        _out(args, importer_mod.tag_bulk_file(conn, args.from_file))
        return 0
    if args.tag_command in ("alias", "parent"):
        if args.tag_command == "alias":
            c = args.alias_command
            if c == "add":
                tid = dbmod.add_tag_alias(conn, args.name, args.target)
                conn.commit()
                _out(args, {"alias": args.name, "tag_id": tid, "target": args.target})
            elif c == "remove":
                n = dbmod.remove_tag_alias(conn, args.name)
                conn.commit()
                _out(args, {"alias": args.name, "removed": n})
            else:
                _out(args, dbmod.list_tag_aliases(conn))
        else:
            c = args.parent_command
            if c == "add":
                dbmod.add_tag_parent(conn, args.name, args.target)
                conn.commit()
                _out(args, {"child": args.name, "parent": args.target})
            elif c == "remove":
                n = dbmod.remove_tag_parent(conn, args.name, args.target)
                conn.commit()
                _out(args, {"child": args.name, "parent": args.target, "removed": n})
            else:
                _out(args, dbmod.list_tag_parents(conn))
        return 0
    aid = _require_ref(conn, args.ref)
    if args.tag_command == "add":
        search_mod.edit_tags(conn, aid, "add", args.tags, note=args.note, namespace=args.ns)
        _out(args, {"asset_id": aid, "added": args.tags, "ns": args.ns})
    else:
        removed = search_mod.edit_tags(conn, aid, "remove", args.tags)
        _out(args, {"asset_id": aid, "removed": removed, "tags": args.tags})
    return 0


def _cmd_rate(conn, args) -> int:
    aid = _require_ref(conn, args.ref)
    v = dbmod.set_rating(conn, aid, args.value, args.note)  # 0..5 check
    conn.commit()
    _out(args, {"asset_id": aid, "rating": v, "note": args.note})
    return 0


def _cmd_relate(conn, args) -> int:
    src = _require_ref(conn, args.src)
    dst = _require_ref(conn, args.dst)
    sess = session_mod.resolve(conn)  # A relate made mid-session is
    # stamped source='session' (model.SOURCE_RANK) and journaled as a
    # note/relate event, so the relation carries the session identity
    # the bare source flag alone would lose.
    changed = relations_mod._write_relation(
        conn, src, dst, args.type, "session" if sess else "manual",
        args.note, validate=not args.force,
    )  # Whitelist, --force escapes
    if sess:
        session_mod.record_event(
            conn, "note", "relate", session=sess, purpose_note=args.note,
            detail={"src": src, "dst": dst, "type": args.type})
    conn.commit()
    _out(args, {"src": src, "dst": dst, "type": args.type, "changed": changed,
                "session": sess["session_uid"] if sess else None})
    return 0


def _merge_meta(dst: dict, src: dict) -> None:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge_meta(dst[k], v)
        else:
            dst[k] = v


def _cmd_export(conn, args) -> int:
    if args.out:
        parent = os.path.dirname(os.path.abspath(args.out))
        if parent:
            os.makedirs(parent, exist_ok=True)
    if args.format == "bibtex":
        text = exporting_mod.format_bibtex(conn)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text)
            _out(args, {"format": "bibtex", "out": args.out, "bytes": len(text)})
        elif args.json:
            _out(args, {"format": "bibtex", "entries": text.count("@book{")})
        else:
            sys.stdout.write(text)
        return 0
    rows = exporting_mod.export_rows(conn, root=args.root, limit=args.limit)
    text = (exporting_mod.format_csv(rows) if args.format == "csv"
            else exporting_mod.format_jsonl(rows))
    if args.out:
        # --out writes the file FIRST (same shape as the bibtex branch);
        # --json only changes the machine-readable summary, it must not
        # silently skip the write.
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        _out(args, {"format": args.format, "out": args.out, "rows": len(rows)})
    elif args.json:
        _out(args, rows)
    else:
        sys.stdout.write(text)
    return 0


def _cmd_annotate(conn, args) -> int:
    aid = _require_ref(conn, args.ref)
    if args.text_file:
        from . import extract as extract_mod

        with open(args.text_file, encoding="utf-8") as f:
            body = f.read()
        chars = extract_mod.write_body(conn, aid, body)
        search_mod.upsert_fts_row(conn, aid)
        conn.commit()
        _out(args, {"asset_id": aid, "chars": chars, "source": args.text_file})
        return 0
    if args.meta_file:
        with open(args.meta_file, encoding="utf-8") as f:
            patch = json.load(f)
    else:
        patch = json.loads(args.meta)
    if not isinstance(patch, dict):
        raise ValueError("--meta must be a JSON object")
    row = conn.execute("SELECT meta FROM assets WHERE asset_id=?", (aid,)).fetchone()
    try:
        meta = json.loads(row["meta"]) if row and row["meta"] else {}
    except (ValueError, TypeError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    _merge_meta(meta, patch)
    conn.execute("UPDATE assets SET meta=? WHERE asset_id=?",
                 (json.dumps(meta, ensure_ascii=False), aid))
    conn.commit()
    _out(args, {"asset_id": aid, "meta": meta})
    return 0


def _cmd_works(conn, args) -> int:
    if args.works_command == "list":
        rows = adopt.works_list(conn, kind=args.kind)
        table_rows = [{k: w.get(k) for k in ("work_id", "title", "kind", "status", "dir")}
                      | {"parts": len(w["parts"])} for w in rows]
        _out(args, rows, _table(table_rows, ["work_id", "title", "kind", "status", "parts", "dir"]))
    elif args.works_command == "add":
        root_id = None
        if args.root:
            rr = conn.execute("SELECT root_id FROM roots WHERE name=?", (args.root,)).fetchone()
            if rr is None:
                raise ValueError(f"unknown root: {args.root}")
            root_id = rr["root_id"]
        work_id = adopt.works_add(conn, args.title, kind=args.kind, dirpath=args.dir,
                                  root_id=root_id)
        conn.commit()
        _out(args, {"work_id": work_id, "title": args.title, "kind": args.kind})
    elif args.works_command == "show":
        w = adopt.works_show(conn, args.work_id)
        if w is None:
            raise ValueError(f"no such work: {args.work_id}")
        _out(args, w)
    elif args.works_command == "report":
        # : slot coverage — which roles the
        # work's parts actually fill
        w = adopt.works_show(conn, args.work_id)
        if w is None:
            raise ValueError(f"no such work: {args.work_id}")
        by_role: dict[str, int] = {}
        for p in w["parts"]:
            by_role[p["role"]] = by_role.get(p["role"], 0) + 1
        out = {"work_id": w.get("work_id"), "title": w.get("title"),
               "kind": w.get("kind"), "status": w.get("status"),
               "parts": len(w["parts"]), "by_role": by_role}
        if args.with_assets:
            # The asset detail in one shot — id/role/note/path/
            # license, so a publication CREDITS/purpose table generates
            out["assets"] = [
                dict(r) for r in conn.execute(
                    """SELECT wp.asset_id, wp.role, wp.note,
                              (SELECT l.path FROM locations l
                                WHERE l.asset_id=wp.asset_id AND l.is_primary=1
                                LIMIT 1) AS path,
                              (SELECT r.license FROM rights r
                                WHERE r.asset_id=wp.asset_id) AS license
                         FROM work_parts wp WHERE wp.work_id=?
                        ORDER BY wp.role, wp.asset_id""", (args.work_id,))]
        _out(args, out)
    elif args.works_command == "part":
        if args.part_command == "add":
            aid = _require_ref(conn, args.ref)
            adopt.work_part_add(conn, args.work_id, aid, args.role,
                                position=args.position, note=args.note)
            conn.commit()
            _out(args, {"work_id": args.work_id, "asset_id": aid, "role": args.role})
    elif args.works_command == "merge":
        _out(args, adopt.works_merge(conn, args.keep_id, args.into_id))
    return 0


def _resolve_collection(conn, ref) -> int:
    """collection_id (int) or name: docs say <coll>, agents pass names."""
    s = str(ref).strip()
    row = None
    if s.isdigit():
        row = conn.execute(
            "SELECT collection_id FROM collections WHERE collection_id=?", (int(s),)
        ).fetchone()
    if row is None:
        row = conn.execute("SELECT collection_id FROM collections WHERE name=?", (s,)).fetchone()
    if row is None:
        raise ValueError(f"no such collection: {ref}")
    return row["collection_id"]


def _cmd_collections(conn, args) -> int:
    if args.collections_command == "list":
        rows = adopt.collections_list(conn)
        table_rows = [{k: c.get(k) for k in ("collection_id", "name", "kind", "parent_id")}
                      | {"assets": len(c["assets"])} for c in rows]
        _out(args, rows, _table(table_rows, ["collection_id", "name", "kind", "parent_id", "assets"]))
    elif args.collections_command == "add":
        cid = adopt.collection_add(conn, args.name, kind=args.kind, parent_id=args.parent,
                                   description=args.description)
        _out(args, {"collection_id": cid, "name": args.name})
    elif args.collections_command == "remove":
        cid = _resolve_collection(conn, args.collection_id)
        ok = adopt.collection_remove(conn, cid)
        _out(args, {"removed": cid, "ok": ok})
    elif args.collections_command == "asset":
        cid = _resolve_collection(conn, args.collection_id)
        if args.asset_command == "add":
            aid = _require_ref(conn, args.ref)
            adopt.collection_asset_add(conn, cid, aid,
                                       position=args.position, note=args.note)
            _out(args, {"collection_id": cid, "asset_id": aid})
        else:
            aid = _require_ref(conn, args.ref)
            ok = adopt.collection_asset_rm(conn, cid, aid)
            _out(args, {"collection_id": cid, "asset_id": aid, "ok": ok})
    return 0


def _cmd_optimize(conn, args) -> int:
    if args.optimize_command == "report":
        result = optimize_mod.optimize_report(conn, rules=args.rules)
        _out(args, result)
        return 0
    # apply
    run_id = args.run_id
    q = "SELECT COUNT(*) FROM optimize_proposals WHERE run_id=? AND state='proposed'"
    params = [run_id]
    if args.rules:
        q += " AND rule IN (%s)" % ",".join("?" * len(args.rules))
        params += args.rules
    if args.actions:
        q += " AND action IN (%s)" % ",".join("?" * len(args.actions))
        params += args.actions
    n = conn.execute(q, params).fetchone()[0]
    if n == 0:
        _out(args, {"run_id": run_id, "applied": 0, "by_action": {}, "note": "nothing to apply"})
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            # Agents/cron/CI — never EOFError on input()
            print(f"run {run_id}: {n} proposed proposal(s) match the filters — "
                  f"non-interactive, pass --yes to apply", file=sys.stderr)
            return 2
        print(f"run {run_id}: {n} proposed proposal(s) match the filters.", file=sys.stderr)
        if args.quarantine_dir:
            print(f"files WILL be moved into {args.quarantine_dir}", file=sys.stderr)
        ans = input("apply? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            print("aborted.", file=sys.stderr)
            return 0
    result = optimize_mod.optimize_apply(
        conn, run_id, rules=args.rules, actions=args.actions,
        quarantine_dir=args.quarantine_dir, decided_by="cli",
    )
    _out(args, result)
    return 0


def _cmd_report(conn, args) -> int:
    if args.report_command == "duplicates":
        if args.near:
            _out(args, near_mod.near_duplicates(
                conn, threshold=args.threshold,
                limit=None if getattr(args, "all", False) else args.limit))
            return 0
        sha_groups = [
            dict(r)
            for r in conn.execute(
                "SELECT sha256, COUNT(*) AS n FROM assets GROUP BY sha256 HAVING n>1"
            )
        ]
        multi_count = conn.execute(
            """SELECT COUNT(*) FROM (SELECT 1 FROM locations GROUP BY asset_id HAVING COUNT(*)>1)"""
        ).fetchone()[0]
        if args.count_only:
            _out(args, {"duplicate_sha_groups": sha_groups,
                        "multi_location_count": multi_count})
            return 0
        multi = [
            dict(r)
            for r in conn.execute(
                """SELECT a.asset_id, a.sha256, COUNT(l.location_id) AS n,
                          group_concat(l.path, ' | ') AS paths
                     FROM assets a JOIN locations l ON l.asset_id=a.asset_id
                    GROUP BY a.asset_id HAVING n>1 ORDER BY n DESC, a.asset_id LIMIT ?""",
                (args.limit,),
            )
        ]
        _out(args, {"duplicate_sha_groups": sha_groups, "multi_location_count": multi_count,
                    "multi_location_assets": multi, "limit": args.limit})
    elif args.report_command == "orphans":
        where, params = optimize_mod.render_orphan_filter()
        total = conn.execute(f"SELECT COUNT(*) {where}", params).fetchone()[0]
        rows = [
            dict(r)
            for r in conn.execute(
                f"""SELECT a.asset_id, a.sha256, l.path {where}
                     ORDER BY a.asset_id LIMIT 200""", params
            )
        ]
        _out(args, {"render_orphans": rows, "count": total})
    elif args.report_command == "missing":
        works = [
            dict(r)
            for r in conn.execute(
                """SELECT w.work_id, w.title, w.dir FROM works w
                    WHERE w.status='active'
                      AND NOT EXISTS (SELECT 1 FROM work_parts wp
                                       WHERE wp.work_id=w.work_id AND wp.role='source')
                    ORDER BY w.work_id"""
            )
        ]
        missing = conn.execute(
            "SELECT COUNT(*) FROM assets WHERE status='missing'"
        ).fetchone()[0]
        # Split the two ways an asset goes missing — edited in place
        # (lifecycle='superseded', collectible by ``ae db gc``) vs truly lost.
        superseded_n = conn.execute(
            "SELECT COUNT(*) FROM assets WHERE status='missing' AND lifecycle='superseded'"
        ).fetchone()[0]
        samples = [
            dict(r)
            for r in conn.execute(
                """SELECT asset_id, sha256, lifecycle, last_seen FROM assets
                    WHERE status='missing' ORDER BY asset_id LIMIT 50"""
            )
        ]
        _out(args, {"works_without_source": works, "missing_assets": missing,
                    "superseded": superseded_n,
                    "truly_missing": missing - superseded_n,
                    "missing_samples": samples})
    elif args.report_command == "uncurated":
        # Curation coverage — assets nobody has tagged, described,
        # or rated. Hash-named bulk exports dominate the uncurated set.
        cur = ("(EXISTS (SELECT 1 FROM asset_tags uc WHERE uc.asset_id=a.asset_id)"
               " OR a.meta LIKE '%\"manifest_desc\"%'"
               " OR a.meta LIKE '%\"okf\"%'"
               " OR a.meta LIKE '%\"caption\"%'"
               " OR a.rating IS NOT NULL)")
        total = conn.execute("SELECT COUNT(*) FROM assets a").fetchone()[0]
        curated = conn.execute(
            f"SELECT COUNT(*) FROM assets a WHERE {cur}").fetchone()[0]
        by_kind = [
            dict(r) for r in conn.execute(
                f"SELECT COALESCE(a.kind,'?') AS kind, COUNT(*) AS n "
                f"FROM assets a WHERE NOT {cur} "
                f"GROUP BY a.kind ORDER BY n DESC LIMIT 10")
        ]
        samples = [
            dict(r) for r in conn.execute(
                f"""SELECT a.asset_id, a.ext, a.kind,
                           (SELECT l.path FROM locations l
                             WHERE l.asset_id=a.asset_id AND l.is_primary=1) AS path
                      FROM assets a WHERE NOT {cur}
                     ORDER BY a.asset_id LIMIT ?""",
                (args.limit,))
        ]
        _out(args, {"total": total, "curated": curated,
                    "uncurated": total - curated,
                    "coverage_pct": (round(100.0 * curated / total, 1)
                                     if total else None),
                    "uncurated_by_kind": by_kind, "samples": samples})
    elif args.report_command == "rights":
        # Rights coverage — --publishable silently drops assets
        # without a rights row (63.5% of a real corpus); this makes the
        # gap visible instead of mysterious
        total = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        with_rights = conn.execute("SELECT COUNT(*) FROM rights").fetchone()[0]
        by_license = [
            dict(r) for r in conn.execute(
                "SELECT COALESCE(license, '(null)') AS license, COUNT(*) AS n "
                "FROM rights GROUP BY license ORDER BY n DESC")]
        missing_by_category = [
            dict(r) for r in conn.execute(
                """SELECT COALESCE(a.category, '?') AS category, COUNT(*) AS n
                     FROM assets a LEFT JOIN rights r ON r.asset_id=a.asset_id
                     WHERE r.asset_id IS NULL
                     GROUP BY a.category ORDER BY n DESC LIMIT 10""")]
        _out(args, {
            "assets": total, "with_rights": with_rights,
            "coverage_pct": (round(100.0 * with_rights / total, 1)
                             if total else None),
            "by_license": by_license,
            "missing_by_category": missing_by_category})
    elif args.report_command == "synonyms":
        # Vocabulary maintenance — the SAME count `ae doctor` reports
        # (service.vocabulary_coverage): terms and topic rules with 0
        # hits in THIS db (the --expand advice is only as good as the
        # table's coverage; 7/122 were dead in a real corpus)
        cov = service.vocabulary_coverage(conn)
        _out(args, {"terms": cov["terms_total"],
                    "dead_count": len(cov["dead_terms"]),
                    "dead": cov["dead_terms"],
                    "topics": cov["topics_total"],
                    "zero_topics": cov["zero_topics"],
                    "profile": cov["profile"]})
    return 0


def _cmd_stats(conn, args) -> int:
    s = search_mod.stats(conn)
    if getattr(args, "json", False):
        # Through _out — db_path/assets/warnings ride along
        # (the temp-db incident class was first spotted ON stats)
        _out(args, s)
        return 0
    print(f"assets={s['assets']}  locations={s['locations']}  bytes={s['bytes']}  "
          f"tags={s['tags']}  works={s['works']}  relations={s['relations']}  "
          f"fts_rows={s['fts_rows']}")
    for section in ("by_root", "by_category", "by_kind", "by_lifecycle", "by_status"):
        rows = s[section]
        cols = list(rows[0].keys()) if rows else []
        if cols:
            print(f"\n{section}:")
            print(_table(rows, cols))
    props = s["proposals"]
    if props:
        print("\nproposals:")
        print(_table(props, ["state", "n"]))
    return 0


def _cmd_export_sidecars(conn, args) -> int:
    result = sidecars_mod.export_sidecars(
        conn, root=args.root, out=args.out, dry_run=args.dry_run,
        only_tagged=args.only_tagged,
        skip_kinds=tuple(args.skip_kinds.split(",")) if args.skip_kinds else (),
    )
    _out(args, result)
    return 0


def _cmd_path(conn, args) -> int:
    aid = search_mod.resolve_ref(conn, args.ref)
    if aid is None:
        raise ValueError(f"unresolved ref: {args.ref}")
    path = dbmod.primary_path(conn, aid)  # C.2: single source
    if getattr(args, "json", False):
        print(json.dumps({"asset_id": aid, "path": path}, ensure_ascii=False))
    else:
        print(path)
    return 0


def _cmd_import(conn, args) -> int:
    dropped = None
    if args.dropped:
        with open(os.path.abspath(os.path.expanduser(args.dropped)), encoding="utf-8") as f:
            dropped = json.load(f)
    result = importer_mod.import_paths(
        conn, args.paths, root=args.root, to=args.to, work_id=args.work,
        role=args.role, tags=args.tags, topic=args.topic, project=args.project,
        license_=args.license_, credit=args.credit, link=args.link,
        report=args.report, recursive=args.recursive, force=args.force,
        keep_tree=args.keep_tree, dry_run=args.dry_run, dropped=dropped,
        purpose=args.purpose, session=args.session,
        allow_closed=args.allow_closed,
    )
    _out(args, result)
    return 0


def _cmd_facets(conn, args) -> int:
    """The browsable vocabulary — values + counts (+ a sample id
    per value) so agents stop guessing --topic/--project/--tag strings."""
    fields = ([args.field] if args.field
              else ["category", "kind", "subtype", "topic", "project", "tag"])
    out: dict = {}
    if args.meta_keys:
        # Which meta keys actually exist, and how populated
        from collections import Counter
        cnt: Counter = Counter()
        for r in conn.execute(
                "SELECT meta FROM assets WHERE meta IS NOT NULL AND meta != ''"):
            try:
                m = json.loads(r["meta"])
            except (ValueError, TypeError):
                continue
            if isinstance(m, dict):
                cnt.update(k for k, v in m.items() if v is not None)
        out["meta_keys"] = {k: cnt[k] for k in sorted(cnt, key=lambda k: -cnt[k])}
    for f in fields:
        if f == "tag":
            rows = conn.execute(
                """SELECT t.name AS value, COUNT(at.asset_id) AS n,
                          MIN(at.asset_id) AS sample_id
                     FROM tags t JOIN asset_tags at ON at.tag_id=t.tag_id
                     GROUP BY t.tag_id ORDER BY n DESC LIMIT ?""", (args.limit,))
        elif f in ("era", "medium"):
            # Meta JSON fields via json_extract
            rows = conn.execute(
                f"""SELECT json_extract(meta, '$.{f}') AS value,
                          COUNT(*) AS n, MIN(asset_id) AS sample_id
                     FROM assets
                     WHERE json_extract(meta, '$.{f}') IS NOT NULL
                     GROUP BY value ORDER BY n DESC LIMIT ?""", (args.limit,))
        elif f == "license":
            rows = conn.execute(
                """SELECT COALESCE(license, '(null)') AS value,
                          COUNT(*) AS n, MIN(asset_id) AS sample_id
                     FROM rights GROUP BY license ORDER BY n DESC LIMIT ?""",
                (args.limit,))
        elif f == "root":
            rows = conn.execute(
                """SELECT r.name AS value, COUNT(DISTINCT l.asset_id) AS n,
                          MIN(l.asset_id) AS sample_id
                     FROM locations l JOIN roots r ON r.root_id=l.root_id
                     GROUP BY r.root_id ORDER BY n DESC LIMIT ?""",
                (args.limit,))
        elif f == "namespace":
            rows = conn.execute(
                """SELECT namespace AS value, COUNT(*) AS n,
                          MIN(tag_id) AS sample_id
                     FROM tags GROUP BY namespace ORDER BY n DESC LIMIT ?""",
                (args.limit,))
        else:
            rows = conn.execute(
                f"""SELECT {f} AS value, COUNT(*) AS n, MIN(asset_id) AS sample_id
                      FROM assets WHERE {f} IS NOT NULL AND {f} != ''
                     GROUP BY {f} ORDER BY n DESC LIMIT ?""", (args.limit,))
        out[f] = [dict(r) for r in rows]
    if args.json:
        _out(args, out)
        return 0
    parts = []
    for f, rows in out.items():
        parts.append(f"## {f}\n" + _table(rows, ["value", "n", "sample_id"]))
    print("\n\n".join(parts))
    return 0


def _cmd_sheet(conn, args) -> int:
    """Pillow contact sheet — refs, or a filtered selection."""
    # --refs is an alias for the positional refs (agents kept
    # trying the flag first); positional wins when both are given.
    refs = args.refs or getattr(args, "refs_opt", None) or []
    if refs:
        items, errors = [], []
        for ref in refs:
            aid = search_mod.resolve_ref(conn, ref)
            if aid is None:
                errors.append({"ref": ref, "error": "unresolved ref"})
                continue
            path = dbmod.primary_path(conn, aid)
            lic = conn.execute("SELECT license FROM rights WHERE asset_id=?", (aid,)).fetchone()
            items.append({
                "asset_id": aid, "path": path or "",
                "title": os.path.basename(path or "") or str(aid),
                "license": lic["license"] if lic else None,
            })
    else:
        # The full search filter surface (the sheet parser
        # carries the search dests)
        rows = search_mod.search(conn, limit=args.limit,
                                 **_search_kwargs(args))
        items = sheet_mod.items_from_rows(rows, conn)
        errors = []
    if not items:
        raise ValueError("nothing to sheet (refs unresolved or no rows)")
    result = sheet_mod.make_sheet(items, args.out, cols=args.cols, thumb=args.thumb)
    result["errors"] = errors
    # The browse layer (review §4.1): what the agent LOOKED at, not only
    # what it took — the coverage probe's root cause was that assets were
    # chosen from contact sheets and the journal could not see browsing
    kw = _search_kwargs(args) if not refs else {}
    recommend_mod.record_view_event(conn, "sheet", {
        "query": kw.get("query"),
        "filters": {k: v for k, v in kw.items()
                    if v not in (None, False, [], {}, 0)},
        "refs": refs or None,
        "cells": result.get("cells"),
        "placeholders": result.get("placeholder_cells"),
        "out": result.get("out")})
    _out(args, result)
    return 0


def _cmd_preview(conn, args) -> int:
    bundle = search_mod.asset_bundle(conn, args.ref)
    if bundle is None:
        raise ValueError(f"unresolved ref: {args.ref}")
    rights = bundle.get("rights") or {}
    info = {
        "asset_id": bundle["asset_id"],
        "path": dbmod.primary_path(conn, bundle["asset_id"]) or "",
        "kind": bundle.get("kind"), "category": bundle.get("category"),
        "subtype": bundle.get("subtype"),
        "width": bundle.get("width"), "height": bundle.get("height"),
        "duration_ms": bundle.get("duration_ms"),
        "license": rights.get("license"), "credit": rights.get("credit"),
        "publishable": bool(rights.get("publishable")),
        "tags": bundle.get("tags", []),
    }
    if args.open_ and info["path"]:
        import subprocess, sys as _sys
        cmd = (["open", info["path"]] if _sys.platform == "darwin"
               else ["xdg-open", info["path"]])
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            info["open_error"] = str(e)
    # The browse layer (review §4.1): a preview is a look — every one
    # records (no dedupe; a repeated preview of one asset is signal)
    recommend_mod.record_view_event(conn, "preview", {
        "ref": args.ref, "asset_id": bundle["asset_id"],
        "path": info["path"], "opened": bool(args.open_)})
    _out(args, info)
    return 0


def _cmd_checkout(conn, args) -> int:
    result = importer_mod.checkout_paths(
        conn, args.refs, to=args.to, credits=args.credits,
        work_id=args.work, role=args.role, link=args.link,
        purpose=args.purpose, session=args.session,
        require_rights=args.require_rights,
        allow_closed=args.allow_closed,
    )
    _out(args, result)
    return 0


def _cmd_export_okf(conn, args) -> int:
    _out(args, okf_mod.export_okf(conn, root=args.root,
                                  only_tagged=args.only_tagged, out=args.out))
    return 0


def _cmd_adopt_okf(conn, args) -> int:
    _out(args, okf_mod.adopt_okf(conn, args.bundle, overwrite=args.overwrite))
    return 0


def _cmd_similar(conn, args) -> int:
    """6 find-similar: the seed's closest dHash pairs (report-only)."""
    _out(args, near_mod.near_duplicates(
        conn, threshold=args.threshold,
        limit=None if args.all else args.limit, seed=args.ref))
    return 0


def _cmd_db(conn, args) -> int:
    if args.db_command == "info":
        info = {
            "db": _db_path(args),
            "db_version": dbmod.db_version(conn),
            "schema_version": dbmod.SCHEMA_VERSION,
            "assets": conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0],
            "locations": conn.execute("SELECT COUNT(*) FROM locations").fetchone()[0],
            "works": conn.execute("SELECT COUNT(*) FROM works").fetchone()[0],
            "fts_rows": conn.execute("SELECT COUNT(*) FROM assets_fts").fetchone()[0],
            "proposals": conn.execute("SELECT COUNT(*) FROM optimize_proposals").fetchone()[0],
            **session_mod.journal_stats(conn),
        }
        _out(args, info, _table([info], list(info.keys())))
    elif args.db_command == "gc":
        # Superseded-missing collection lives in db.gc_assets —
        # shared with the MCP db tool; now_iso-format cutoff,
        # live-location guard, uniform pre-check output,
        # negative-days rejection.
        _out(args, dbmod.gc_assets(conn, days=args.days, dry_run=args.dry_run))
    elif args.db_command == "check-fts":
        # Per-tag asset_tags vs FTS tags_text drift audit; a clean
        # report has no "drift"/"hint" keys.
        _out(args, dbmod.check_fts(conn))
    else:
        n = search_mod.reindex_fts(conn)
        _out(args, {"fts_rows": n})
    return 0


def _cmd_mcp(conn, args) -> int:
    from . import mcp as mcp_mod

    mcp_mod.serve(conn)
    return 0


def _dispatch(conn, args) -> int:
    cmd = args.command
    if cmd == "init":
        return _cmd_init(conn, args)
    if cmd == "root":
        return _cmd_root(conn, args)
    if cmd == "scan":
        return _cmd_scan(conn, args)
    if cmd == "adopt-manifest":
        return _cmd_adopt_manifest(conn, args)
    if cmd == "adopt-listscan":
        return _cmd_adopt_listscan(conn, args)
    if cmd == "infer-relations":
        return _cmd_infer_relations(conn, args)
    if cmd == "search":
        return _cmd_search(conn, args)
    if cmd == "recommend":
        return _cmd_recommend(conn, args)
    if cmd == "vec":
        return _cmd_vec(conn, args)
    if cmd == "model":
        return _cmd_model(conn, args)
    if cmd == "get":
        return _cmd_get(conn, args)
    if cmd == "tags":
        return _cmd_tags(conn, args)
    if cmd == "tag":
        return _cmd_tag(conn, args)
    if cmd == "rate":
        return _cmd_rate(conn, args)
    if cmd == "relate":
        return _cmd_relate(conn, args)
    if cmd == "annotate":
        return _cmd_annotate(conn, args)
    if cmd == "export":
        return _cmd_export(conn, args)
    if cmd == "import-sidecars":
        result = sidecars_mod.import_sidecars(
            conn, root=args.root, out=args.out, dry_run=args.dry_run)
        _out(args, result)
        return 0
    if cmd == "journal":
        return _cmd_journal(conn, args)
    if cmd == "doctor":
        return _cmd_doctor(conn, args)
    if cmd == "fetch":
        return _cmd_fetch(conn, args)
    if cmd == "works":
        return _cmd_works(conn, args)
    if cmd == "collections":
        return _cmd_collections(conn, args)
    if cmd == "optimize":
        return _cmd_optimize(conn, args)
    if cmd == "report":
        return _cmd_report(conn, args)
    if cmd == "stats":
        return _cmd_stats(conn, args)
    if cmd == "export-sidecars":
        return _cmd_export_sidecars(conn, args)
    if cmd == "db":
        return _cmd_db(conn, args)
    if cmd == "path":
        return _cmd_path(conn, args)
    if cmd == "import":
        return _cmd_import(conn, args)
    if cmd == "facets":
        return _cmd_facets(conn, args)
    if cmd == "sheet":
        return _cmd_sheet(conn, args)
    if cmd == "preview":
        return _cmd_preview(conn, args)
    if cmd == "session":
        return _cmd_session(conn, args)
    if cmd == "checkout":
        return _cmd_checkout(conn, args)
    if cmd == "export-okf":
        return _cmd_export_okf(conn, args)
    if cmd == "adopt-okf":
        return _cmd_adopt_okf(conn, args)
    if cmd == "similar":
        return _cmd_similar(conn, args)
    if cmd == "mcp":
        return _cmd_mcp(conn, args)
    raise ValueError(f"unknown command: {cmd}")


# ------------------------------------------------------------------ parser

def _add_search_filters(p) -> None:
    """The shared filter surface of `search` and `sheet` One
    surface — `sheet --query X --media` used to reject --media, so the
    contact sheet mixed docs into the page while search did not).
    The flags are grouped for --help readability (same dests, same
    parity — the MCP twin keeps 14 top-level params and moves the rest
    into the `filters` object)."""
    gq = p.add_argument_group("query shape")
    gq.add_argument("--query")
    gq.add_argument("--any", action="store_true",
                    help="OR-combine the query terms (a long "
                         "natural-language query AND-combined returns 0 "
                         "rows when no single row holds every term)")
    gq.add_argument("--expand", action="store_true",
                    help="OR synonyms: tag_aliases targets + rules.SYNONYMS "
                         "(cross-language bridge); plural stems too "
                         "(students -> student)")
    gq.add_argument("--exact", action="store_true",
                    help="FTS token/phrase match without the prefix wildcard "
                         "(Francis must not rank francisco-rizi first); "
                         "suppresses the LIKE-only tier for Latin terms")
    gq.add_argument("--substring", action="store_true",
                    help="LIKE fallback for every term, not just CJK")
    gq.add_argument("--max-ms", type=float,
                    help="slow-query budget in ms (default 1000): past "
                         "it a hint says so — a LIKE-tier body scan "
                         "names the char count, any slower query reports "
                         "its ms. Labels a hint, does NOT abort")
    gk = p.add_argument_group("presets & kinds")
    gk.add_argument("--kind", action="append",
                    help="repeatable/comma-joined; a value naming a "
                         "category acts as --category")
    gk.add_argument("--exclude-kind", action="append")
    gk.add_argument("--media", action="store_true",
                    help="preset: visual/audio kinds only — photo, "
                         "plate, image, vector, animation, video, font, "
                         "music; curated hero kinds (photo/plate/vector) "
                         "get the x2 prior and rank above "
                         "uncurated rows")
    gk.add_argument("--hero", action="store_true",
                    help="preset: hero kinds only — photo/plate/vector "
                         "(the media preset with the prior)")
    gk.add_argument("--curated", action="store_true",
                    help="only curated assets: has a tag, a description "
                         "(manifest/OKF/caption), or a rating")
    gk.add_argument("--publishable", action="store_true",
                    help="only assets with rights.publishable=1 — an asset "
                         "without a rights row counts as not publishable "
                         "(ae report rights shows the coverage)")
    gt = p.add_argument_group("tags")
    gt.add_argument("--tag", action="append", dest="tags")
    gt.add_argument("--tag-ns")
    gt.add_argument("--tag-not", action="append", dest="tag_not")
    gf = p.add_argument_group("filters")
    gf.add_argument("--category")
    gf.add_argument("--subtype")
    gf.add_argument("--topic")
    gf.add_argument("--project")
    gf.add_argument("--root")
    gf.add_argument("--license")
    gf.add_argument("--status")
    gf.add_argument("--lifecycle")
    gf.add_argument("--rating-min", type=float)
    gf.add_argument("--min-bytes", type=int)
    gf.add_argument("--max-bytes", type=int)
    gf.add_argument("--has-dims", action="store_true")
    gf.add_argument("--min-width", type=int)
    gf.add_argument("--max-width", type=int)
    gf.add_argument("--min-height", type=int)
    gf.add_argument("--max-height", type=int)
    gf.add_argument("--orient", choices=["portrait", "landscape", "square"])
    gf.add_argument("--era", help="meta.era filter (annotate --meta "
                                  '{"era": "13th"}); free-form')
    gf.add_argument("--medium", help="meta.medium filter; free-form")
    gf.add_argument("--subject", action="append",
                    help="subject-namespace tag filter (convenience for "
                         "--tag subject:X; repeatable)")
    gd = p.add_argument_group("diversity")
    gd.add_argument("--diverse", action="store_true",
                    help="fold near-duplicate rows out in rank order — "
                         "dHash, shared provenance, relation edges "
                         "; the kept row carries `also: [ids]` "
                         "(the sheet cell says so too)")
    gd.add_argument("--diverse-threshold", type=int, default=5,
                    help="max Hamming distance for --diverse (default 5, "
                         "the `ae similar` metric)")
    gd.add_argument("--diverse-stem", action="store_true",
                    help="--diverse: also fold on tag-overlap + filename-"
                         "stem prefix — opt-in because a real corpus "
                         "cannot tell same-work crops from a chapter's "
                         "figure series without user intent")
    gv = p.add_argument_group("vector recall")
    gv.add_argument("--vec", type=int, default=0, metavar="K",
                    help="vector-recall quota (the v2 tier): embed the "
                         "query, join up to K cosine-top members to the "
                         "page (FTS members keep their order; vec seats "
                         "come off the tail when the page is full). "
                         "0 = lexical only; needs `ae vec build`")
    gv.add_argument("--vec-model",
                    help="asset_vecs model label (default: the most "
                         "recently built one)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ae", description="asset-engine — headless data-asset management engine",
        epilog="""commands
  Browse   search  get  path  sheet  preview  similar  facets  tags  stats  report  doctor
  Edit     tag  rate  relate  annotate  works  collections  optimize  session
  Move     root  scan  adopt-manifest  adopt-listscan  adopt-okf  export
           export-okf  export-sidecars  import-sidecars  infer-relations
           fetch  import  checkout
  Admin    init  db  mcp
""",
    )
    p.add_argument("--version", action="version", version=f"asset-engine {__version__}")
    # --db works before AND after the subcommand. SUPPRESS on both so a
    # leaf default never clobbers a group/top-level value.
    p.add_argument("--db", default=argparse.SUPPRESS,
                   help=f"DB path (env AE_DB, default {DEFAULT_DB})")
    p.add_argument("--profile", default=argparse.SUPPRESS,
                   help="profile.toml extending the rule sets — topics/"
                        "dirs/hero (env AE_PROFILE; default built-ins)")
    sub = p.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", default=argparse.SUPPRESS,
                        help=f"DB path (env AE_DB, default {DEFAULT_DB})")
    common.add_argument("--profile", default=argparse.SUPPRESS,
                        help="profile.toml (env AE_PROFILE)")

    ip = sub.add_parser("init", parents=[common],
                        help="create/migrate the database; saves the DB path "
                            "to ~/.config/asset-engine/config")
    ip.add_argument("--no-save-config", action="store_true",
                    help="do not persist the DB path to the user config")
    ip.add_argument("--json", action="store_true")

    rp = sub.add_parser("root", parents=[common], help="manage roots")
    rsub = rp.add_subparsers(dest="root_command", required=True)
    ra = rsub.add_parser("add", parents=[common], help="root add <name> <path>")
    ra.add_argument("name")
    ra.add_argument("path")
    ra.add_argument("--json", action="store_true")
    rl = rsub.add_parser("list", parents=[common], help="root list")
    rl.add_argument("--json", action="store_true")
    rr = rsub.add_parser("remove", parents=[common], help="root remove <name>")
    rr.add_argument("name")
    rr.add_argument("--force", action="store_true",
                    help="detach even with locations (assets stay; rescan relinks)")
    rr.add_argument("--json", action="store_true")

    sp = sub.add_parser("scan", parents=[common], help="scan roots")
    sp.add_argument("roots", nargs="*", help="root names (default: all)")
    sp.add_argument("--all", action="store_true", help="scan all registered roots")
    sp.add_argument("--rehash", action="store_true")
    sp.add_argument("--reextract", action="store_true",
                    help="re-run extractors on unchanged files (backfill dims/text "
                         "for assets scanned before an extractor existed)")
    sp.add_argument("--limit", type=int)
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("adopt-manifest", parents=[common],
                        help="adopt a manifest.jsonl (sha256 + path rows) into the DB")
    sp.add_argument("path")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("adopt-listscan", parents=[common],
                        help="adopt a list-scan JSON snapshot (work structure)")
    sp.add_argument("path")
    sp.add_argument("--root", help="root the snapshot describes (default: first root)")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("infer-relations", parents=[common], help="infer relations")
    sp.add_argument("--rule")
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser(
        "search", parents=[common], help="facet+FTS+tag search",
        epilog="""examples:
  ae search --query cathedral --media
  ae search --query 玫瑰窗 --expand --media
  ae search --tag seal --kind photo,plate --rating-min 4

--json (and the MCP search tool) return one shape:
  {"rows": [{"asset_id": 1, "name": "seal-01.jpg", "path": "...",
             "kind": "photo", "category": "photos", "tags": ["seal"],
             "score": -3.2, "why": ["tag:seal", "path"], "curated": 1,
             "snippet": "...", "sha256": "...", ...}],
   "hints": ["using db /path/assets.db (32476 assets)",
             "20 media hits in the full result set -- try --media ..."],
   "media_hits": 20, "hero_hits": 3, "db_path": "...", "assets": 32476}
media_hits/hero_hits are full-set counts (null when the hint gate is
off; hero_hits needs --media/--hero). hints[0] is the db identity line
, then any config-db warnings; a zero-row result
with narrowing filters (--era/--orient/--publishable/…) carries a
filter-diagnosis hint — the filter, not the corpus, emptied it.
    Row fields: asset_id, name, path, sha256, bytes, ext,
category, kind, subtype, topic, project, status, lifecycle, rating,
width, height, duration_ms, tags, why Which field/tag/desc/
synonym hit; substring), curated, license/publishable/
attribution_required (Null when no rights row), era/medium (meta
JSON), also (--diverse folded ids), score, snippet.""")
    _add_search_filters(sp)
    sp.add_argument("--sheet", metavar="PATH",
                    help="also render a contact sheet of the result page "
                         "(cells: #id, license, dims, why)")
    sp.add_argument("--cols", type=int, default=5)
    sp.add_argument("--thumb", type=int, default=256)
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--offset", type=int, default=0)
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("get", parents=[common], help="full asset bundle by ref")
    sp.add_argument("ref")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("tags", parents=[common], help="list/intern tags")
    sp.add_argument("--namespace")
    sp.add_argument("--query")
    sp.add_argument("--asset", help="tags of this asset ref")
    sp.add_argument("--limit", type=int, default=200,
                    help="max rows (0 = all; 3,516 tags is a lot "
                         "of unbounded output)")
    sp.add_argument("--json", action="store_true")

    tp = sub.add_parser("tag", parents=[common], help="tag add|remove")
    tsub = tp.add_subparsers(dest="tag_command", required=True)
    ta = tsub.add_parser("add", parents=[common])
    ta.add_argument("ref")
    ta.add_argument("tags", nargs="+")
    ta.add_argument("--ns")
    ta.add_argument("--note")
    ta.add_argument("--json", action="store_true")
    tr = tsub.add_parser("remove", parents=[common])
    tr.add_argument("ref")
    tr.add_argument("tags", nargs="+")
    tr.add_argument("--json", action="store_true")
    tal = tsub.add_parser("alias", parents=[common],
                          help="tag alias management (aliases already resolve "
                               "in tag add/remove/search)")
    asub = tal.add_subparsers(dest="alias_command", required=True)
    aa = asub.add_parser("add", parents=[common])
    aa.add_argument("name", help="alias (normalized on store)")
    aa.add_argument("target", help="existing tag (display name or alias)")
    aa.add_argument("--json", action="store_true")
    ar = asub.add_parser("remove", parents=[common])
    ar.add_argument("name")
    ar.add_argument("--json", action="store_true")
    al = asub.add_parser("list", parents=[common])
    al.add_argument("--json", action="store_true")
    tb = tsub.add_parser("bulk", parents=[common],
                         help="batch tag add from a jsonl file — one "
                              "{ref|refs, tags, ns?} object per line "
                              "95 photos = one file, not 95 "
                              "commands)")
    tb.add_argument("--from-file", required=True)
    tb.add_argument("--json", action="store_true")
    tpz = tsub.add_parser("parent", parents=[common],
                          help="tag parent management (declarative hints; no "
                               "query-time inheritance yet)")
    pxsub = tpz.add_subparsers(dest="parent_command", required=True)
    pa = pxsub.add_parser("add", parents=[common])
    pa.add_argument("name", help="child tag")
    pa.add_argument("target", help="parent tag")
    pa.add_argument("--json", action="store_true")
    pr = pxsub.add_parser("remove", parents=[common])
    pr.add_argument("name")
    pr.add_argument("target")
    pr.add_argument("--json", action="store_true")
    pl = pxsub.add_parser("list", parents=[common])
    pl.add_argument("--json", action="store_true")

    sp = sub.add_parser("rate", parents=[common], help="set rating")
    sp.add_argument("ref")
    sp.add_argument("value", type=float)
    sp.add_argument("--note")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("relate", parents=[common],
                        help="manual relation (type: generated-by | version-of | "
                             "translation-of | part-of | duplicate-of | variant-of | "
                             "source-of)")
    sp.add_argument("src")
    sp.add_argument("dst")
    sp.add_argument("type")
    sp.add_argument("--note")
    sp.add_argument("--force", action="store_true",
                    help="write a type outside the known relation vocabulary")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("annotate", parents=[common],
                        help="merge JSON into assets.meta, or write a text body "
                            "(--text-file: the SLM backfill path — external "
                            "PDF→MD/OCR products land in texts.body + FTS)")
    sp.add_argument("ref")
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--meta")
    g.add_argument("--meta-file")
    g.add_argument("--text-file", dest="text_file")
    sp.add_argument("--json", action="store_true")

    wp = sub.add_parser("works", parents=[common], help="works model")
    wsub = wp.add_subparsers(dest="works_command", required=True)
    wl = wsub.add_parser("list", parents=[common])
    wl.add_argument("--kind")
    wl.add_argument("--json", action="store_true")
    wnew = wsub.add_parser("add", parents=[common], help="works add <title>")
    wnew.add_argument("title")
    wnew.add_argument("--kind", default="project")
    wnew.add_argument("--dir")
    wnew.add_argument("--root")
    wnew.add_argument("--json", action="store_true")
    ws = wsub.add_parser("show", parents=[common])
    ws.add_argument("work_id", type=int)
    ws.add_argument("--json", action="store_true")
    wr = wsub.add_parser("report", parents=[common],
                         help="slot coverage: which roles the parts fill")
    wr.add_argument("work_id", type=int)
    wr.add_argument("--with-assets", action="store_true",
                    help="include the asset detail (id/role/note/path/"
                         "license): one-shot publication "
                         "CREDITS/purpose table")
    wr.add_argument("--json", action="store_true")
    wpa = wsub.add_parser("part", parents=[common])
    psub = wpa.add_subparsers(dest="part_command", required=True)
    wadd = psub.add_parser("add", parents=[common])
    wadd.add_argument("work_id", type=int)
    wadd.add_argument("ref")
    wadd.add_argument("--role", required=True)
    wadd.add_argument("--position", type=int)
    wadd.add_argument("--note")
    wadd.add_argument("--json", action="store_true")
    wm = wsub.add_parser("merge", parents=[common])
    wm.add_argument("keep_id", type=int)
    wm.add_argument("into_id", type=int)
    wm.add_argument("--json", action="store_true")

    cp = sub.add_parser("collections", parents=[common], help="collections")
    csub = cp.add_subparsers(dest="collections_command", required=True)
    cl = csub.add_parser("list", parents=[common])
    cl.add_argument("--json", action="store_true")
    ca = csub.add_parser("add", parents=[common])
    ca.add_argument("name")
    ca.add_argument("--kind", default="manual")
    ca.add_argument("--parent", type=int)
    ca.add_argument("--description")
    ca.add_argument("--json", action="store_true")
    cr = csub.add_parser("remove", parents=[common])
    cr.add_argument("collection_id", help="collection_id or name")
    cr.add_argument("--json", action="store_true")
    casset = csub.add_parser("asset", parents=[common])
    casub = casset.add_subparsers(dest="asset_command", required=True)
    caa = casub.add_parser("add", parents=[common])
    caa.add_argument("collection_id", help="collection_id or name")
    caa.add_argument("ref")
    caa.add_argument("--position", type=int)
    caa.add_argument("--note")
    caa.add_argument("--json", action="store_true")
    car = casub.add_parser("rm", parents=[common])
    car.add_argument("collection_id", help="collection_id or name")
    car.add_argument("ref")
    car.add_argument("--json", action="store_true")

    op = sub.add_parser("optimize", parents=[common], help="optimize report/apply")
    osub = op.add_subparsers(dest="optimize_command", required=True)
    ore = osub.add_parser("report", parents=[common])
    ore.add_argument("--rule", action="append", dest="rules")
    ore.add_argument("--json", action="store_true")
    opa = osub.add_parser("apply", parents=[common])
    opa.add_argument("run_id", type=int)
    opa.add_argument("--rule", action="append", dest="rules")
    opa.add_argument("--action", action="append", dest="actions")
    opa.add_argument("--quarantine-dir")
    opa.add_argument("--yes", action="store_true")
    opa.add_argument("--json", action="store_true")

    rpp = sub.add_parser("report", parents=[common],
                         help="duplicates|orphans|missing|uncurated|"
                              "rights|synonyms")
    rpsub = rpp.add_subparsers(dest="report_command", required=True)
    for name in ("duplicates", "orphans", "missing", "uncurated",
                 "rights", "synonyms"):
        r = rpsub.add_parser(name, parents=[common])
        r.add_argument("--json", action="store_true")
        if name == "duplicates":
            r.add_argument("--limit", type=int, default=50)
            r.add_argument("--count-only", action="store_true")
            r.add_argument("--near", action="store_true",
                           help="dHash near-duplicate candidates (report only)")
            r.add_argument("--all", action="store_true",
                           help="with --near: every within-threshold pair "
                                "(range_search shape; no --limit truncation)")
            r.add_argument("--threshold", type=int, default=5,
                           help="max Hamming distance for --near (default 5)")
        if name == "uncurated":
            r.add_argument("--limit", type=int, default=20,
                           help="sample rows to show (default 20)")

    sp = sub.add_parser("stats", parents=[common], help="counts + bytes")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("export-sidecars", parents=[common], help="export .ae sidecars")
    sp.add_argument("--root")
    sp.add_argument("--out")
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--only-tagged", action="store_true")
    sp.add_argument("--skip-kinds", help="comma-separated kinds to skip (e.g. code,font)")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("export", parents=[common],
                        help="CSV/JSONL/BibTeX interchange export (read-only snapshot)")
    sp.add_argument("--format", choices=("csv", "jsonl", "bibtex"), default="csv")
    sp.add_argument("--root")
    sp.add_argument("--limit", type=int)
    sp.add_argument("--out", help="write to this file instead of stdout")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser("import-sidecars", parents=[common],
                        help="read .ae/*.json mirrors back into the DB "
                             "(tags -> manual, rating, rights)")
    sp.add_argument("--root")
    sp.add_argument("--out")
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--json", action="store_true")

    dp = sub.add_parser("db", parents=[common],
                        help="db info|reindex-fts|check-fts|gc")
    dsub = dp.add_subparsers(dest="db_command", required=True)
    di = dsub.add_parser("info", parents=[common])
    di.add_argument("--json", action="store_true")
    dr = dsub.add_parser("reindex-fts", parents=[common])
    dr.add_argument("--json", action="store_true")
    dcf = dsub.add_parser("check-fts", parents=[common],
                          help="DB<->FTS drift audit")
    dcf.add_argument("--json", action="store_true")
    dg = dsub.add_parser("gc", parents=[common],
                         help="collect superseded missing assets older than --days")
    dg.add_argument("--days", type=int, default=30)
    dg.add_argument("--dry-run", action="store_true")
    dg.add_argument("--json", action="store_true")

    sp = sub.add_parser("path", parents=[common],
                        help="primary location path of a ref (fetch convenience)")
    sp.add_argument("ref")
    sp.add_argument("--json", action="store_true")

    sp = sub.add_parser(
        "import", parents=[common],
        help="deposit files under a root (scan-ingest + metadata). NOTE: the "
             "default --link hardlink shares the inode with the source — "
             "in-place edits to the source rewrite the corpus copy and "
             "supersede on the next rescan; use --link copy for artifacts "
             "you will edit",
    )
    sp.add_argument("paths", nargs="+")
    sp.add_argument("--root")
    sp.add_argument("--to", help="root-relative destination directory")
    sp.add_argument("--work", type=int, help="attach to this work (default role: asset)")
    sp.add_argument("--role", default="asset")
    sp.add_argument("--tag", action="append", dest="tags")
    sp.add_argument("--topic")
    sp.add_argument("--project")
    sp.add_argument("--license", dest="license_")
    sp.add_argument("--credit")
    sp.add_argument("--link", choices=("hardlink", "copy", "move"), default="hardlink")
    sp.add_argument("--report", help="write the deposit record JSON here")
    sp.add_argument("--purpose", help="journal: why these assets entered "
                    "(session event purpose_note)")
    sp.add_argument("--session", help="journal target (uid|id; default: "
                    "resolve — explicit > AE_SESSION > newest open)")
    sp.add_argument("--allow-closed", action="store_true",
                    help="with --session: append to a closed session "
                         "instead of erroring")
    sp.add_argument("--dropped", help="JSON file: the agent's list of "
                    "deliberately dropped files ({path,bytes,reason,...}), "
                    "merged into --report (D-5)")
    sp.add_argument("--recursive", action="store_true",
                    help="walk directories (FLATTENS into the destination "
                         "unless --keep-tree)")
    sp.add_argument("--keep-tree", action="store_true",
                    help="with --recursive: preserve the walked directory "
                         "structure under the destination (D-1)")
    sp.add_argument("--dry-run", action="store_true",
                    help="plan only: per-file {src,dest,kind,category,sha,"
                         "dedupe} without touching disk or DB (D-2)")
    sp.add_argument("--force", action="store_true",
                    help="deposit into a directory the root's .aeignore skips")
    sp.add_argument("--json", action="store_true")

    fp = sub.add_parser("facets", parents=[common],
                        help="facet values + counts (Browse before you query)")
    fp.add_argument("--field", choices=("category", "kind", "subtype", "topic",
                                        "project", "tag", "era", "medium",
                                        "license", "root", "status",
                                        "lifecycle", "namespace"))
    fp.add_argument("--limit", type=int, default=40)
    fp.add_argument("--meta-keys", action="store_true",
                    help="top-level meta keys + counts Which "
                         "meta vocabulary actually exists)")
    fp.add_argument("--json", action="store_true")

    dc = sub.add_parser("doctor", parents=[common],
                        help="environment + db health report")
    dc.add_argument("--json", action="store_true")

    fc = sub.add_parser("fetch", parents=[common],
                        help="Wikimedia Commons search -> download -> import "
                             "with rights/provenance (not a crawler)")
    fc.add_argument("--query", required=True)
    fc.add_argument("--source", default="commons", choices=["commons"])
    fc.add_argument("--limit", type=int, default=10)
    fc.add_argument("--width", type=int, default=1280,
                    help="standard width (1280/960/500/330; nearest used)")
    fc.add_argument("--out", default="fetch-out",
                    help="deposit directory (default ./fetch-out)")
    fc.add_argument("--cache",
                    help="download cache (default $XDG_CACHE_HOME/"
                         "asset-engine/fetch)")
    fc.add_argument("--license")
    fc.add_argument("--credit")
    fc.add_argument("--role", default="source")
    fc.add_argument("--work", type=int)
    fc.add_argument("--root", help="target root (out_dir must live under it)")
    fc.add_argument("--purpose", help="journal: why these assets entered")
    fc.add_argument("--session", help="journal target (uid|id; default: "
                    "resolve — explicit > AE_SESSION > newest open)")
    fc.add_argument("--allow-closed", action="store_true",
                    help="with --session: append to a closed session "
                         "instead of erroring")
    fc.add_argument("--json", action="store_true")

    shp = sub.add_parser(
        "sheet", parents=[common],
        help="Pillow contact sheet: refs or a filtered selection",
        epilog="""--json fields: {"out", "cols", "rows", "cells",
"placeholder_cells" (docs/missing thumbs rendered as grey placeholders),
"errors" (unresolved refs), "db_path", "assets"}.
With no refs, the FULL search filter surface applies —
`sheet --query X --media` no longer mixes docs into the sheet.""")
    shp.add_argument("refs", nargs="*",
                     help="asset refs (positional; --refs is an alias — "
                          "positional wins when both are given)")
    shp.add_argument("--refs", nargs="*", dest="refs_opt",
                     help="alias for the positional refs")
    _add_search_filters(shp)
    shp.add_argument("--limit", type=int, default=100)
    shp.add_argument("--out", required=True)
    shp.add_argument("--cols", type=int, default=5)
    shp.add_argument("--thumb", type=int, default=256)
    shp.add_argument("--json", action="store_true")

    pv = sub.add_parser("preview", parents=[common],
                        help="path + dims + rights + tags of one asset")
    pv.add_argument("ref")
    pv.add_argument("--open", action="store_true", dest="open_")
    pv.add_argument("--json", action="store_true")

    co = sub.add_parser("checkout", parents=[common],
                        help="take assets out with their rights trail")
    co.add_argument("refs", nargs="+")
    co.add_argument("--to", required=True)
    co.add_argument("--credits", help="append a Markdown credits table here")
    co.add_argument("--work", type=int)
    co.add_argument("--role", default="reference")
    co.add_argument("--link", choices=("copy", "hardlink", "move"), default="copy")
    co.add_argument("--purpose", help="journal: why these assets left "
                    "(without it the event inherits the session's purpose, "
                    "or lands in `ae session gaps`)")
    co.add_argument("--session", help="journal target (uid|id; default: "
                    "resolve — explicit > AE_SESSION > newest open)")
    co.add_argument("--allow-closed", action="store_true",
                    help="with --session: append to a closed session "
                         "instead of erroring")
    co.add_argument("--require-rights", action="store_true",
                    help="refuse the whole checkout when a ref has no "
                         "rights row (or a NULL license) — without it, "
                         "each gap is named in the result's warnings "
                         "")
    co.add_argument("--json", action="store_true")

    sp = sub.add_parser("session", parents=[common],
                        help="session journal: what moved, when, why")
    ssub = sp.add_subparsers(dest="session_command", required=True)
    so = ssub.add_parser("open", parents=[common], help="open a session")
    so.add_argument("--project")
    so.add_argument("--harness")
    so.add_argument("--harness-session-id")
    so.add_argument("--purpose")
    so.add_argument("--allow-multiple", action="store_true",
                    help="permit a second open session for the same "
                         "project (parallel agents)")
    so.add_argument("--test", action="store_true",
                    help="verification session: the coverage probe, "
                         "the export and the backtest exclude it")
    so.add_argument("--synthetic", action="store_true",
                    help="simulated session (the virtual user): same "
                         "exclusions — never the gate, the dev/holdout "
                         "split, or the promotion count")
    so.add_argument("--json", action="store_true")
    sn = ssub.add_parser("note", parents=[common],
                         help="note on the active (or given) session")
    sn.add_argument("text", nargs="*",
                    help="[<session>] <text> — the first token is a session "
                         "ref only when it resolves")
    sn.add_argument("--json", action="store_true")
    sc = ssub.add_parser("close", parents=[common])
    sc.add_argument("session", nargs="?")
    sc.add_argument("--json", action="store_true")
    sa = ssub.add_parser("annotate", parents=[common],
                         help="fill in the purpose (and/or a note; "
                              "--event fills an event's purpose_note — "
                              "the gaps repair path)")
    sa.add_argument("session", nargs="?")
    sa.add_argument("--purpose")
    sa.add_argument("--note")
    sa.add_argument("--event", type=int,
                    help="event id (from `session gaps`) — needs --purpose")
    sa.add_argument("--test", action="store_true",
                    help="mark the session as verification")
    sa.add_argument("--no-test", action="store_true",
                    help="clear the test mark")
    sa.add_argument("--synthetic", action="store_true",
                    help="mark the session as simulated (virtual user)")
    sa.add_argument("--no-synthetic", action="store_true",
                    help="clear the synthetic mark")
    sa.add_argument("--json", action="store_true")
    sl = ssub.add_parser("list", parents=[common])
    sl.add_argument("--project")
    sl.add_argument("--since")
    sl.add_argument("--status", choices=("open", "closed"))
    sl.add_argument("--json", action="store_true")
    sh = ssub.add_parser("show", parents=[common],
                         help="the session timeline (default: active; "
                              "read events hide unless --all)")
    sh.add_argument("session", nargs="?")
    sh.add_argument("--all", action="store_true",
                    help="include the read events")
    sh.add_argument("--json", action="store_true")
    sa2 = ssub.add_parser("assets", parents=[common],
                          help="the assets a session moved")
    sa2.add_argument("session", nargs="?")
    sa2.add_argument("--json", action="store_true")
    st = ssub.add_parser("touched", parents=[common],
                         help="reverse: everything the journal knows about "
                              "one asset")
    st.add_argument("ref")
    st.add_argument("--json", action="store_true")
    sg = ssub.add_parser("gaps", parents=[common],
                         help="the ask-user queue: sessions/events without "
                              "a purpose (with the repair command per "
                              "event)")
    sg.add_argument("--project")
    sg.add_argument("--since")
    sg.add_argument("--json", action="store_true")

    sf = ssub.add_parser("find", parents=[common],
                         help="LIKE search over session purposes and notes")
    sf.add_argument("text")
    sf.add_argument("--json", action="store_true")

    se = ssub.add_parser("export", parents=[common],
                         help="training-data builder over resolved "
                              "recommend events (stored renders, soft "
                              "targets over accepted letters)")
    se.add_argument("--for-train", action="store_true",
                    help="required — the export's intent marker")
    se.add_argument("--out")
    se.add_argument("--project")
    se.add_argument("--since")
    se.add_argument("--format", choices=("jsonl", "startlux"),
                    default="jsonl")
    se.add_argument("--include-unresolved", action="store_true",
                    help="also export miss/superseded/pending windows "
                         "(eval/audit; the default exports accepted only)")
    se.add_argument("--include-synthetic", action="store_true",
                    help="the SIM's own export: include the synthetic "
                    "(virtual-user) sessions — the real library never "
                    "passes this")
    se.add_argument("--cap", type=int, default=recommend_mod.EXPORT_SESSION_CAP,
                    help=f"samples kept per session (default "
                         f"{recommend_mod.EXPORT_SESSION_CAP}; the victims "
                         "ride the report as dropped_by_cap)")
    se.add_argument("--json", action="store_true")

    vc = sub.add_parser("vec", parents=[common],
                        help="embedding recall (v2): build | info | search")
    vsub = vc.add_subparsers(dest="vec_command", required=True)
    vb = vsub.add_parser("build", parents=[common],
                         help="embed every asset the model lacks (incremental)")
    vb.add_argument("--model", help="model label (default bge-m3; "
                                    "AE_VEC_MODEL overrides)")
    vb.add_argument("--limit", type=int,
                    help="embed at most this many (smoke/test)")
    vb.add_argument("--batch", type=int, default=64)
    vb.add_argument("--max-len", type=int, default=512)
    vb.add_argument("--text-chars", type=int, default=400,
                    help="max chars of body/desc per asset text")
    vb.add_argument("--timeout", type=float, default=3600.0)
    vb.add_argument("--rebuild", action="store_true",
                    help="replace the model's rows instead of filling gaps")
    vb.add_argument("--prune", action="store_true",
                    help="drop vectors whose asset is gone first")
    vb.add_argument("--json", action="store_true")
    vi = vsub.add_parser("info", parents=[common],
                         help="the asset_vecs table")
    vi.add_argument("--json", action="store_true")
    vs = vsub.add_parser("search", parents=[common],
                         help="pure vector search (no FTS — the diagnostic)")
    vs.add_argument("--query", required=True)
    vs.add_argument("-k", type=int, default=10)
    vs.add_argument("--model")
    vs.add_argument("--json", action="store_true")

    rec = sub.add_parser("recommend", parents=[common],
                         help="the recommendation ladder: engine recall -> "
                              "R0 -> house render -> letter readout; "
                              "journaled as a recommend event")
    rec.add_argument("query_pos", nargs="?", metavar="QUERY",
                     help="the task description (or --query)")
    rec.add_argument("--query",
                     help="the task description (flag form of the positional)")
    rec.add_argument("--k", type=int, default=recommend_mod.MAX_CANDIDATES,
                     help=f"candidates to rank (cap {recommend_mod.MAX_CANDIDATES}"
                          " + none)")
    rec.add_argument("--model", default="auto",
                     help="auto|r0|v0|v1[:tag]|none|shadow")
    rec.add_argument("--session",
                     help="session ref (strict; default: resolve)")
    rec.add_argument("--project")
    rec.add_argument("--exclude", action="append",
                     help="orient=square | tag:X | license=X | kind=X | "
                          "media (engine-enforced), or free text "
                          "(prompt-only)")
    rec.add_argument("--explore", type=int, default=0,
                     help="explore seats for journal-unseen assets")
    rec.add_argument("--seed", type=int,
                     help="candidate-order shuffle seed (deterministic)")
    rec.add_argument("--kind")
    rec.add_argument("--tags", action="append")
    rec.add_argument("--media", action="store_true")
    rec.add_argument("--hero", action="store_true")
    rec.add_argument("--curated", action="store_true")
    rec.add_argument("--license")
    rec.add_argument("--publishable", action="store_true")
    rec.add_argument("--expand", action="store_true")
    rec.add_argument("--any", action="store_true")
    rec.add_argument("--exact", action="store_true")
    rec.add_argument("--substring", action="store_true")
    rec.add_argument("--vec", type=int, default=0, metavar="K",
                     help="vector-recall quota for the recall tier "
                          "(needs `ae vec build`; rides the event's filters)")
    rec.add_argument("--vec-model")
    rec.add_argument("--include-superseded", action="store_true",
                     help="lift the lifecycle hard exclusion (a purpose "
                          "naming a version WANTS the superseded render)")
    rec.add_argument("--interleave", action="store_true",
                     help="team-draft interleave R0 and the model (the "
                          "promotion-window experiment; turns the "
                          "ε-coin off for the call)")
    rec.add_argument("--json", action="store_true")

    jp = sub.add_parser("journal", parents=[common],
                        help="journal maintenance (retention)")
    jsub = jp.add_subparsers(dest="journal_command", required=True)
    jpu = jsub.add_parser("purge", parents=[common],
                          help="delete events older than --before (sessions "
                               "stay; --for-train files are the operator's)")
    jpu.add_argument("--before", required=True,
                     help="ISO date — events created before it die "
                          "(string comparison on the ISO stamp)")
    jpu.add_argument("--project")
    jpu.add_argument("--dry-run", action="store_true",
                     help="report the count without deleting")
    jpu.add_argument("--json", action="store_true")

    mo = sub.add_parser("model", parents=[common],
                        help="the recommendation ladder's model state: "
                             "discovery, letter pin, route, counters")
    mo.add_argument("--json", action="store_true")

    eo = sub.add_parser("export-okf", parents=[common],
                        help="OKF description-layer mirror (one .md per asset + index.md)")
    eo.add_argument("--root")
    eo.add_argument("--only-tagged", action="store_true")
    eo.add_argument("--out", default="okf-bundle")
    eo.add_argument("--json", action="store_true")

    ao = sub.add_parser("adopt-okf", parents=[common],
                        help="read an OKF bundle back (description -> texts.body, "
                            "tags; recurses into subdirectories)")
    ao.add_argument("bundle")
    ao.add_argument("--overwrite", action="store_true",
                    help="let bundle descriptions replace existing bodies "
                         "(default: write only into empty bodies)")
    ao.add_argument("--json", action="store_true")

    sim = sub.add_parser("similar", parents=[common],
                         help="find-similar: near-duplicate pairs (dHash) "
                              "involving one asset")
    sim.add_argument("ref", help="asset id / sha256 / path")
    sim.add_argument("--threshold", type=int, default=5,
                     help="max Hamming distance (<= 7, default 5)")
    sim.add_argument("--limit", type=int, default=200,
                     help="closest pairs to report (default 200)")
    sim.add_argument("--all", action="store_true",
                     help="every within-threshold pair for the seed")
    sim.add_argument("--json", action="store_true")

    sub.add_parser("mcp", parents=[common], help="run the MCP stdio server")

    return p


def main(argv=None) -> int:
    if hasattr(signal, "SIGPIPE"):
        try:
            signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # `ae … | head` parity
        except (ValueError, OSError):
            pass
    args = build_parser().parse_args(argv)
    # The profile resolves once per process (rules caches it) —
    # --profile before the subcommand, else AE_PROFILE
    _prof = getattr(args, "profile", None)
    rules_mod.set_profile(_prof or os.environ.get("AE_PROFILE"),
                          source="--profile" if _prof else "AE_PROFILE")
    conn = None
    try:
        if rules_mod.profile_path() and args.command != "doctor":
            # Validation is eager: a broken profile must fail EVERY
            # command, not only the ones that use the topic rules
            # (search/facets/sheet never load it lazily and would
            # silently run built-ins). Doctor is exempt:
            # it REPORTS a broken profile (profile_state catches and
            # labels it) instead of dying before it can.
            rules_mod.profile()
        conn = _open_db(args)  # Resolution errors land here too
        return _dispatch(conn, args)
    except (ValueError, TypeError, OSError, sqlite3.Error) as e:
        # Clean message + exit 2 instead of a traceback
        # (OSError: --dropped/--meta-file pointing at a missing file;
        #  ValueError: no database found — only `ae init` creates one)
        print(f"error: {e}", file=sys.stderr)
        return 2
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    raise SystemExit(main())