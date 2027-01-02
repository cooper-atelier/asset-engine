"""asset_engine/service.py — the payload builders shared by CLI and MCP.

The surfaces stay thin: cli.py parses argparse, mcp.py speaks JSON-RPC,
and the payload construction — the db identity, the config helpers, the
doctor report, the search response — lives here. The layering rule
(``tests/test_layering.py``): mcp.py imports the service, never the
cli's privates.
"""

from __future__ import annotations

import os
import shutil
import sqlite3

from . import db as dbmod
from . import rules as rules_mod
from . import search as search_mod
from . import session as session_mod

# The resolved db identity, set by the cli's _open_db: db_path,
# db_source, warnings (config-db soft warnings), conn. Both surfaces
# read it — the server shares the process, so it is always current.
IDENTITY: dict = {}


def identity_warnings() -> list[str]:
    return list(IDENTITY.get("warnings") or [])


def config_path() -> str:
    """XDG_CONFIG_HOME-aware config location (rules.config_dir)."""
    return os.path.join(rules_mod.config_dir(), "config")


def read_config_db() -> tuple[str | None, str]:
    """(absolute db path, config path) from the config file."""
    cfg = config_path()
    if not os.path.exists(cfg):
        return None, cfg
    try:
        with open(cfg, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("db") and "=" in line:
                    v = line.split("=", 1)[1].strip()
                    if v:
                        # Hand-written (or older) configs may hold a
                        # relative path — it is cwd-dependent, so normalise
                        # at read time as well as at save time.
                        return os.path.abspath(os.path.expanduser(v)), cfg
    except OSError:
        pass
    return None, cfg


def search_payload(conn: sqlite3.Connection, **filters) -> dict:
    """The search response as ONE shape for both surfaces:
    search_response + db identity + the slow-query ms + the config-db
    warnings after the identity hint. The §1.5 search-event hook rides
    here — the one chokepoint both surfaces (CLI + MCP) go through."""
    stats: dict = {}
    resp = search_mod.search_response(conn, stats=stats, **filters)
    resp["db_path"] = conn.execute("PRAGMA database_list").fetchone()[2]
    resp["assets"] = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    resp["ms"] = stats.get("ms")
    # The out-param becomes part of the response — the vec tier's
    # cost (embed_ms/added/error) and the slow-query guard's numbers
    # were visible only through hints; agents read JSON
    resp["stats"] = stats
    w = identity_warnings()
    if w:
        resp["hints"][1:1] = w
    from . import recommend as rec_mod
    rec_mod.record_search_event(
        conn, filters.get("query"),
        {k: v for k, v in filters.items()
         if k not in ("query", "limit", "offset", "max_ms", "stats")},
        [r["asset_id"] for r in resp["rows"][:10]])
    return resp


def vocabulary_coverage(conn: sqlite3.Connection) -> dict:
    """Which vocabulary terms have 0 hits in THIS db — the
    report-synonyms count, shared by `ae report synonyms` and
    `ae doctor` (the zero-cost half of the rule externalization: a
    topic/synonym vocabulary the corpus never touches is visible
    without a second command)."""
    terms: set[str] = set()
    for k, vs in rules_mod.synonyms().items():
        terms.add(k)
        terms.update(vs)
    dead = []
    for t in sorted(terms):
        pat = "%" + search_mod.like_escape(t) + "%"
        hit = (conn.execute(
                   "SELECT 1 FROM locations WHERE path LIKE ? "
                   "ESCAPE '\\' LIMIT 1", (pat,)).fetchone()
               or conn.execute(
                   "SELECT 1 FROM texts WHERE body LIKE ? ESCAPE '\\' "
                   "LIMIT 1", (pat,)).fetchone()
               or conn.execute(
                   "SELECT 1 FROM tags t JOIN asset_tags at2 "
                   "ON at2.tag_id=t.tag_id WHERE t.name LIKE ? "
                   "ESCAPE '\\' OR t.norm LIKE ? ESCAPE '\\' LIMIT 1",
                   (pat, pat)).fetchone())
        if not hit:
            dead.append(t)
    # Topic rules: zero path hits across the primary locations
    paths = [r[0] for r in conn.execute(
        "SELECT path FROM locations WHERE is_primary=1")]
    zero_topics = []
    for name, rx in rules_mod.topic_rules():
        if not any(rx.search(p) for p in paths):
            zero_topics.append(name)
    return {"terms_total": len(terms), "dead_terms": dead,
            "topics_total": len(rules_mod.topic_rules()),
            "zero_topics": zero_topics,
            "profile": rules_mod.profile_path()}


def _cand_count(p: str):
    try:
        c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            return c.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        finally:
            c.close()
    except (sqlite3.Error, OSError):
        return None


def doctor_payload(conn: sqlite3.Connection) -> dict:
    """The doctor report as a plain dict — the CLI `ae doctor --json`
    and the MCP `doctor` tool share it verbatim."""
    cfgp = config_path()
    cfg_text = None
    if os.path.exists(cfgp):
        try:
            with open(cfgp, encoding="utf-8") as f:
                cfg_text = f.read().strip()
        except OSError:
            cfg_text = None
    roots = []
    for r in conn.execute(
            "SELECT root_id, name, path FROM roots ORDER BY root_id"):
        n = conn.execute("SELECT COUNT(*) FROM locations WHERE root_id=?",
                         (r["root_id"],)).fetchone()[0]
        roots.append({"root_id": r["root_id"], "name": r["name"],
                      "path": r["path"], "locations": n})
    assets = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    locations = conn.execute("SELECT COUNT(*) FROM locations").fetchone()[0]
    curated = conn.execute(
        f"SELECT COUNT(*) FROM assets a WHERE {search_mod._CURATED_COND}"
    ).fetchone()[0]
    checkout = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # Db candidates — which path each resolution source names
    # and how many assets it holds (the temp-db incident class: "which
    # db am I in" should never need a second command to answer)
    cands: list[dict] = []
    seen: set[str] = set()
    for src_name, p in (("AE_DB", os.environ.get("AE_DB")),
                        ("config", read_config_db()[0]),
                        ("checkout", os.path.join(checkout, "data", "assets.db"))):
        if p and os.path.realpath(p) not in seen:
            seen.add(os.path.realpath(p))
            cands.append({"source": src_name, "path": p,
                          "assets": _cand_count(p)})
    return {
        "db_path": IDENTITY.get("db_path"),
        "db_source": IDENTITY.get("db_source"),
        "db_candidates": cands,
        "schema_version": dbmod.SCHEMA_VERSION,
        "assets": assets,
        "locations": locations,
        "curated": curated,
        "curated_coverage_pct": round(100.0 * curated / assets, 1) if assets else None,
        "roots": roots,
        "fts_drift": dbmod.check_fts(conn),
        "last_seen": conn.execute(
            "SELECT MAX(last_seen) FROM assets").fetchone()[0],
        "config": {"path": cfgp, "exists": os.path.exists(cfgp),
                   "content": cfg_text},
        "shim": {"ae_on_path": shutil.which("ae"),
                 "checkout_bin": os.path.join(checkout, "bin", "ae")},
        "session": session_mod.journal_stats(conn),
        # a broken profile raises inside topic_rules() — doctor reports it
        # via "profile" instead of tracebacking
        "vocabulary": (vocabulary_coverage(conn)
                       if profile_state().get("valid") is not False
                       else {"error": "profile failed to load"}),
        "profile": profile_state(),
        "recommend": recommend_state(conn),
        # The recall-first gate, replayed read-only (review §4.2: a doctor
        # staple + the benchmark repo's regression) — cheap when the journal
        # has no moments yet, ~seconds when it does
        "coverage": rec_mod_coverage(conn),
        "journal_hygiene": journal_hygiene(conn),
        # The vec tier's table state (v2 recall) — empty until
        # `ae vec build`, never a traceback
        "vec": vec_state(conn),
    }


def vec_state(conn: sqlite3.Connection) -> dict:
    """The vec tier behind a try/except — the same posture as the
    coverage probe: doctor reports the embedding table (models,
    coverage, the embedder in play) or the error, never tracebacks."""
    from . import vec as vec_mod
    try:
        return vec_mod.vec_info(conn)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def journal_hygiene(conn: sqlite3.Connection) -> dict:
    """The journal self-audit (review §4.8): the hygiene classes the
    round-25/26 events introduced, counted WHERE THEY STILL EXIST —
    pre-hygiene-fix absolute paths in event details, no-op scan notes, test
    sessions, sessions over the export cap. One line in doctor; the
    operator's purge/annotate/`--include-unresolved` decisions read it."""
    from . import recommend as rec_mod
    def one(sql, *args):
        return conn.execute(sql, args).fetchone()[0]
    return {
        "events": one("SELECT COUNT(*) FROM asset_events"),
        "oldest": one("SELECT MIN(created_at) FROM asset_events"),
        "abs_path_events": one(
            """SELECT COUNT(*) FROM asset_events WHERE detail LIKE '%/Users/%'
                  OR detail LIKE '%/tmp/%' OR detail LIKE '%/home/%'
                  OR detail LIKE '%/var/%'"""),
        "noop_scans": one(
            """SELECT COUNT(*) FROM asset_events WHERE kind='note'
                  AND op='scan'
                 AND COALESCE(json_extract(detail,'$.new'),0)=0
                 AND COALESCE(json_extract(detail,'$.updated'),0)=0
                 AND COALESCE(json_extract(detail,'$.missing'),0)=0"""),
        "test_sessions": one(
            """SELECT COUNT(*) FROM sessions WHERE meta LIKE '%"test": true%'"""),
        "synthetic_sessions": one(
            """SELECT COUNT(*) FROM sessions
                 WHERE meta LIKE '%"synthetic": true%'"""),
        "over_cap_sessions": one(
            f"""SELECT COUNT(*) FROM (SELECT session_id FROM asset_events
                    WHERE kind='recommend' GROUP BY session_id
                    HAVING COUNT(*) > ?)""",
            rec_mod.EXPORT_SESSION_CAP),
    }


def rec_mod_coverage(conn: sqlite3.Connection) -> dict:
    """coverage_probe behind a try/except — doctor reports a recall that
    errors as `error`, never tracebacks (same discipline as vocabulary)."""
    from . import recommend as rec_mod
    try:
        return rec_mod.coverage_probe(conn)
    except Exception as exc:  # a probe is diagnostic, never load-bearing
        return {"error": str(exc)}


def recommend_state(conn: sqlite3.Connection) -> dict:
    """The ladder's state for doctor: model discovery, the pinned letter
    ids, the router's decision + reason, and the counters that decided
    it. `route: v0 (collecting, 87/200)` in one line."""
    from . import recommend as rec_mod
    rt = rec_mod.route(conn)
    cfg = rec_mod.model_config() or {}
    return {
        "model_dir": rec_mod.model_dir(),
        "source": rec_mod.model_source(),
        "installed": rec_mod.model_installed(),
        "kernel": rec_mod.kernel_dir(),
        "server": rec_mod.server_url(),
        "letter_ids_pinned": len(cfg.get("letter_token_ids") or []) == 26,
        "render_ver": rec_mod.RENDER_VER,
        "route": {k: v for k, v in rt.items() if k != "counts"},
        "counts": rt.get("counts") or {},
    }


def profile_state() -> dict:
    """Which profile file is active (or none) and whether it loads —
    doctor answers "which profile am I in" without a second command.
    A broken profile is a hard error on every command that sets it
    (main() validates eagerly); this reports the state, never raises."""
    p = rules_mod.profile_path()
    if not p:
        return {"path": None, "source": None, "valid": None}
    source = rules_mod.profile_source()
    try:
        rules_mod.profile()
        return {"path": p, "source": source, "valid": True}
    except ValueError as e:
        return {"path": p, "source": source, "valid": False, "error": str(e)}