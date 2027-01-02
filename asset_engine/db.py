"""SQLite connection, migrations, and row helpers.

All writes go through engine functions (no external writers). FTS is
maintained manually (no triggers): ``assets_fts`` is **contentless**
(``content='', contentless_delete=1``) — index only, ``rowid = asset_id``;
text bodies live in ``texts.body`` (source of truth) and
``search.upsert_fts_row`` / ``search.refresh_fts`` keep the index in sync.
Contentless tables return NULL for column reads, so consumers use ``rowid``.

``migrate`` applies ``MIGRATIONS`` in order plus the structural v1->v2 step
(bodies FTS->texts.body, content table -> contentless, reindex) and records
``schema_meta(key='DB_VERSION')``.
"""

from __future__ import annotations

import os
import sqlite3

from .model import SOURCE_RANK, norm_tag, split_tag, tag_display

SCHEMA_VERSION = 7

_FTS_DDL = """
CREATE VIRTUAL TABLE assets_fts USING fts5(
  asset_id UNINDEXED, path, tags_text, facets_text, text_body,
  content='', contentless_delete=1,
  tokenize = 'unicode61 remove_diacritics 2');
-- contentless (index only; bodies live in texts.body; rowid = asset_id).
-- contentless_delete=1 lets ``DELETE WHERE rowid=?`` work without values.
-- unicode61 (not unicode64): the original tokenizer name, registered in every
-- sqlite build since FTS5 landed; sqlite 3.53.1 in the uv-managed 3.12
-- registers ascii/porter/unicode61 but not unicode64. Same CJK/diacritic
-- behavior (CJK runs tokenize whole; prefix match works).
"""

# v3: the description-layer bigram index — adopted descriptions
# (meta.manifest_desc / meta.okf) + tags + path, CJK runs pre-split into
# overlapping bigrams by search.bigram_tokens, so mid-run CJK matches
# score via bm25 instead of the 151 MB texts.body LIKE scan. Book bodies
# stay on LIKE; this table is the few-MB description layer.
_DESC_FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS assets_desc_fts USING fts5(
  desc_text, content='', contentless_delete=1, tokenize='unicode61');
"""

_DDL_V1 = """
CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE roots (
  root_id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, path TEXT NOT NULL,
  label TEXT, registered_at TEXT NOT NULL DEFAULT (datetime('now')));

CREATE TABLE assets (
  asset_id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE, bytes INTEGER NOT NULL,
  ext TEXT, mime TEXT, width INTEGER, height INTEGER, duration_ms INTEGER,
  category TEXT, kind TEXT, subtype TEXT, topic TEXT, project TEXT,
  status TEXT NOT NULL DEFAULT 'ok',
  lifecycle TEXT NOT NULL DEFAULT 'active',
  rating REAL, rating_note TEXT,
  mtime_ns INTEGER, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
  meta TEXT);

CREATE INDEX idx_assets_category ON assets(category, kind);
CREATE INDEX idx_assets_topic ON assets(topic);
CREATE INDEX idx_assets_rating ON assets(rating);
CREATE INDEX idx_assets_lifecycle ON assets(lifecycle);

CREATE TABLE locations (
  location_id INTEGER PRIMARY KEY,
  asset_id INTEGER NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
  root_id INTEGER REFERENCES roots(root_id),
  path TEXT NOT NULL, inode INTEGER, size INTEGER, mtime_ns INTEGER,
  is_primary INTEGER NOT NULL DEFAULT 0, note TEXT,
  UNIQUE(asset_id, path));
CREATE INDEX idx_locations_asset ON locations(asset_id);
CREATE INDEX idx_locations_path ON locations(path);

CREATE TABLE scan_state (
  path TEXT PRIMARY KEY, root_id INTEGER, inode INTEGER, size INTEGER, mtime_ns INTEGER,
  sha256 TEXT, asset_id INTEGER, scanned_at TEXT NOT NULL);

CREATE TABLE tags (
  tag_id INTEGER PRIMARY KEY, name TEXT NOT NULL, norm TEXT NOT NULL,
  namespace TEXT NOT NULL DEFAULT 'tag', description TEXT,
  UNIQUE(namespace, norm));

CREATE TABLE asset_tags (
  asset_id INTEGER NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
  tag_id INTEGER NOT NULL REFERENCES tags(tag_id) ON DELETE CASCADE,
  source TEXT NOT NULL DEFAULT 'manual',
  note TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (asset_id, tag_id));
CREATE INDEX idx_asset_tags_tag ON asset_tags(tag_id);

CREATE TABLE tag_aliases (alias_norm TEXT PRIMARY KEY,
  tag_id INTEGER NOT NULL REFERENCES tags(tag_id) ON DELETE CASCADE, source TEXT);
CREATE TABLE tag_parents (parent_id INTEGER NOT NULL REFERENCES tags(tag_id) ON DELETE CASCADE,
  child_id INTEGER NOT NULL REFERENCES tags(tag_id) ON DELETE CASCADE,
  PRIMARY KEY (parent_id, child_id));

CREATE TABLE works (
  work_id INTEGER PRIMARY KEY, title TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'book',
  dir TEXT, root_id INTEGER REFERENCES roots(root_id),
  status TEXT NOT NULL DEFAULT 'active', meta TEXT, UNIQUE(dir));
CREATE TABLE work_parts (
  work_id INTEGER NOT NULL REFERENCES works(work_id) ON DELETE CASCADE,
  asset_id INTEGER NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  position INTEGER, note TEXT,
  PRIMARY KEY (work_id, asset_id, role));

CREATE TABLE relations (
  relation_id INTEGER PRIMARY KEY,
  src_id INTEGER NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
  dst_id INTEGER NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
  type TEXT NOT NULL,
  note TEXT, source TEXT NOT NULL DEFAULT 'manual',
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(src_id, dst_id, type));
CREATE INDEX idx_relations_src ON relations(src_id, type);
CREATE INDEX idx_relations_dst ON relations(dst_id, type);

CREATE TABLE rights (
  asset_id INTEGER PRIMARY KEY REFERENCES assets(asset_id) ON DELETE CASCADE,
  license TEXT, credit TEXT,
  attribution_required INTEGER NOT NULL DEFAULT 0, publishable INTEGER NOT NULL DEFAULT 1,
  note TEXT);

CREATE TABLE provenance (
  provenance_id INTEGER PRIMARY KEY,
  asset_id INTEGER NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
  source_path TEXT, source_root TEXT, harvested_by TEXT, harvested_at TEXT, note TEXT);

CREATE TABLE texts (
  asset_id INTEGER PRIMARY KEY REFERENCES assets(asset_id) ON DELETE CASCADE,
  kind TEXT, chars INTEGER, truncated INTEGER NOT NULL DEFAULT 0, extracted_at TEXT,
  body TEXT);

""" + _FTS_DDL + """

CREATE TABLE collections (
  collection_id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  parent_id INTEGER REFERENCES collections(collection_id) ON DELETE CASCADE,
  kind TEXT NOT NULL DEFAULT 'manual', description TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE collection_assets (
  collection_id INTEGER NOT NULL REFERENCES collections(collection_id) ON DELETE CASCADE,
  asset_id INTEGER NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
  position INTEGER, note TEXT, PRIMARY KEY (collection_id, asset_id));

CREATE TABLE optimize_runs (
  run_id INTEGER PRIMARY KEY, kind TEXT NOT NULL,
  rules TEXT, started_at TEXT NOT NULL, finished_at TEXT, summary TEXT);
CREATE TABLE optimize_proposals (
  proposal_id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES optimize_runs(run_id) ON DELETE CASCADE,
  asset_id INTEGER NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
  rule TEXT NOT NULL,
  action TEXT NOT NULL,
  payload TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'proposed',
  decided_by TEXT, decided_at TEXT);
CREATE INDEX idx_proposals_state ON optimize_proposals(state, rule);
"""

_VECS_DDL = """
CREATE TABLE IF NOT EXISTS asset_vecs (
  asset_id INTEGER NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
  model    TEXT NOT NULL,
  dim      INTEGER NOT NULL,
  vec      BLOB NOT NULL,
  built_at TEXT NOT NULL,
  text_ver TEXT,
  embedder_rev TEXT,
  max_len INTEGER,
  PRIMARY KEY (asset_id, model)
);
CREATE INDEX IF NOT EXISTS idx_asset_vecs_model ON asset_vecs(model);
"""

MIGRATIONS: list[tuple[int, str]] = [(1, _DDL_V1), (6, _VECS_DDL)]


def _migrate_v2(conn: sqlite3.Connection) -> None:
    """v1 -> v2: text bodies move out of the FTS content table into
    ``texts.body``; ``assets_fts`` becomes contentless (index only). Bodies
    then survive FTS loss and ``reindex_fts`` reads them back from texts."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(texts)")}
    if "body" not in cols:
        conn.execute("ALTER TABLE texts ADD COLUMN body TEXT")
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='assets_fts'"
    ).fetchone()
    if row is not None and "content=''" not in (row["sql"] or ""):
        # legacy content table: bodies -> texts (rows that have one, then
        # orphans the FTS had but texts didn't), drop, recreate contentless.
        conn.execute(
            """INSERT INTO texts(asset_id, kind, chars, truncated, extracted_at, body)
               SELECT f.rowid, 'legacy', length(f.text_body), 0, datetime('now'), f.text_body
                 FROM assets_fts f LEFT JOIN texts t ON t.asset_id=f.rowid
                WHERE t.asset_id IS NULL AND f.text_body IS NOT NULL AND f.text_body != ''"""
        )
        conn.execute(
            """UPDATE texts SET body=(SELECT f.text_body FROM assets_fts f
                                       WHERE f.rowid=texts.asset_id)
                WHERE body IS NULL"""
        )
        conn.execute("DROP TABLE assets_fts")
        conn.execute(_FTS_DDL)
    from . import search

    search.reindex_fts(conn)
    # the dropped legacy FTS content table leaves ~its size in free pages;
    # VACUUM reclaims them (autocommit — no open transaction here).
    try:
        conn.execute("VACUUM")
    except sqlite3.Error:
        pass
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES('DB_VERSION', '2') "
        "ON CONFLICT(key) DO UPDATE SET value='2'"
    )


def _migrate_v3(conn: sqlite3.Connection) -> None:
    """v2 -> v3: description-layer bigram index. Existing DBs
    get the table + a full populate (reindex_desc); fresh DBs reach it
    through the same migrate() chain."""
    conn.executescript(_DESC_FTS_DDL)
    from . import search

    search.reindex_desc(conn)
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES('DB_VERSION', '3') "
        "ON CONFLICT(key) DO UPDATE SET value='3'"
    )


_SESSION_JOURNAL_DDL = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id         INTEGER PRIMARY KEY,
  session_uid        TEXT NOT NULL UNIQUE,
  project            TEXT,
  harness            TEXT,
  harness_session_id TEXT,
  purpose            TEXT,
  status             TEXT NOT NULL DEFAULT 'open',
  opened_at          TEXT NOT NULL,
  closed_at          TEXT,
  meta               TEXT
);
CREATE TABLE IF NOT EXISTS asset_events (
  event_id     INTEGER PRIMARY KEY,
  session_id   INTEGER NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
  asset_id     INTEGER REFERENCES assets(asset_id),
  kind         TEXT NOT NULL,
  op           TEXT,
  detail       TEXT,
  purpose_note TEXT,
  source       TEXT NOT NULL DEFAULT 'agent',
  created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_asset_events_session ON asset_events(session_id);
CREATE INDEX IF NOT EXISTS idx_asset_events_asset ON asset_events(asset_id);
"""


def _migrate_v4(conn: sqlite3.Connection) -> None:
    """v3 -> v4: session journal. pi
    journals the conversation; the engine journals the asset events of the
    conversation plus a pointer back to it. Additive — no reindex."""
    conn.executescript(_SESSION_JOURNAL_DDL)
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES('DB_VERSION', '4') "
        "ON CONFLICT(key) DO UPDATE SET value='4'"
    )


_BODY_FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS assets_body_fts USING fts5(
  body_bi, content='', contentless_delete=1, tokenize='unicode61');
"""


def _migrate_v7(conn: sqlite3.Connection) -> None:
    """v6 -> v7: the vec index becomes reproducible — every row carries
    the text formula version, the weights identity and the max_len it
    was built with, so a changed formula (or weights) under the same
    model label is DETECTED (vec info / doctor ask for --rebuild)
    instead of silently mixing two vector generations under one label.
    Pre-v7 rows stay NULL — NULL is 'formula unknown', i.e. stale."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(asset_vecs)")}
    if not cols:
        return
    for name, decl in (("text_ver", "TEXT"), ("embedder_rev", "TEXT"),
                       ("max_len", "INTEGER")):
        if name not in cols:
            conn.execute(
                f"ALTER TABLE asset_vecs ADD COLUMN {name} {decl}")


def _migrate_v5(conn: sqlite3.Connection) -> None:
    """v4 -> v5: the body-layer bigram index. CJK body terms probe
    unicode61 as one whole-run token and fall to LIKE — the cost scales
    with the corpus, not --limit (15-21 s for 数学/几何 on the real db,
    and the benchmark assessment pinned the per-candidate bm25 as the
    cliff). Bodies are pre-split into overlapping bigrams so the MATCH
    is primary and LIKE a drift diagnostic. Populate: reindex_body_fts
    (~0.5 s per 145M chars)."""
    conn.executescript(_BODY_FTS_DDL)
    from . import search

    search.reindex_body_fts(conn)
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES('DB_VERSION', '5') "
        "ON CONFLICT(key) DO UPDATE SET value='5'"
    )


def connect(path: str | os.PathLike) -> sqlite3.Connection:
    path = str(path)
    if path != ":memory:":
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    # CLI + MCP server + background scans are concurrent surfaces in real
    # use; wait (5s) instead of failing straight away on "database is locked"
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def db_version(conn: sqlite3.Connection) -> int:
    has = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'"
    ).fetchone()
    if not has:
        return 0
    row = conn.execute("SELECT value FROM schema_meta WHERE key='DB_VERSION'").fetchone()
    return int(row[0]) if row else 0


def migrate(conn: sqlite3.Connection) -> int:
    current = db_version(conn)
    for ver, sql in MIGRATIONS:
        if ver > current:
            conn.executescript(sql)
            # Upsert — the v1 entry never re-ran on an existing db, but
            # a later MIGRATIONS entry does (the v5 db takes the v6 DDL
            # and the row already says '5')
            conn.execute(
                "INSERT INTO schema_meta(key, value) VALUES('DB_VERSION', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(ver),)
            )
    if current < 2:
        _migrate_v2(conn)
    if current < 3:
        _migrate_v3(conn)
    if current < 4:
        _migrate_v4(conn)
    if current < 5:
        _migrate_v5(conn)
    if current < 7:
        _migrate_v7(conn)
    conn.commit()
    return max(current, SCHEMA_VERSION)


def init_db(path: str | os.PathLike) -> sqlite3.Connection:
    conn = connect(path)
    migrate(conn)
    return conn


def primary_path(conn: sqlite3.Connection, asset_id: int) -> str:
    """The asset's primary location path (C.2 single source): the location
    with ``is_primary=1``, else the lowest ``location_id``; ``''`` when the
    asset has no locations. Equivalent to the old scattered
    ``ORDER BY is_primary DESC, location_id LIMIT 1`` copies."""
    r = conn.execute(
        """SELECT path FROM locations WHERE asset_id=?
            ORDER BY is_primary DESC, location_id LIMIT 1""", (asset_id,),
    ).fetchone()
    return r["path"] if r else ""


# ------------------------------------------------------------------ time + tags helpers

def now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_tag(conn: sqlite3.Connection, name: str, namespace: str | None = None,
               description: str | None = None) -> int:
    """Intern a tag; ``namespace=None`` splits ``ns:local`` from the name."""
    if namespace is None:
        ns, local = split_tag(name)
    else:
        ns = str(namespace).strip()
        local = str(name).strip()
        # Explicit ns + an already-prefixed name -> strip the
        # prefix (idempotent). "tag add 51 subject:zzz --ns subject"
        # used to produce name='subject:subject:zzz' / norm='subject:zzz'
        # — the --subject filter then missed it.
        if local.casefold().startswith(ns.casefold() + ":"):
            local = local[len(ns) + 1:]
    norm = norm_tag(local)
    if not norm:
        raise ValueError("empty tag name")
    # An alias resolves to its target tag instead of forking a new tag
    # with the alias's own name (aligns tag add with tag remove, which
    # already resolves aliases). Explicit --ns still wins.
    if namespace is None:
        a = conn.execute(
            "SELECT tag_id FROM tag_aliases WHERE alias_norm IN (?,?)",
            (norm, norm_tag(name)),
        ).fetchone()
        if a is not None:
            return a["tag_id"]
    row = conn.execute(
        "SELECT tag_id FROM tags WHERE namespace=? AND norm=?", (ns, norm)
    ).fetchone()
    if row is not None:
        return row["tag_id"]
    cur = conn.execute(
        "INSERT INTO tags(name, norm, namespace, description) VALUES(?,?,?,?)",
        (tag_display(ns, local), norm, ns, description),
    )
    return cur.lastrowid


RATING_MAX = 5.0


def set_rating(conn: sqlite3.Connection, asset_id: int, value: float,
               note: str | None = None) -> float:
    """Validate + store a 0..5 rating. Shared by CLI and MCP."""
    v = float(value)
    if not (0.0 <= v <= RATING_MAX):
        raise ValueError(f"rating out of range 0..{RATING_MAX:g}: {value!r}")
    conn.execute(
        "UPDATE assets SET rating=?, rating_note=COALESCE(?, rating_note) WHERE asset_id=?",
        (v, note, asset_id),
    )
    return v


def gc_assets(conn: sqlite3.Connection, days: int = 30, dry_run: bool = False) -> dict:
    """Collect assets that went missing via in-place supersede
    (``status='missing' ∧ lifecycle='superseded'``) older than ``days``.
    Shared by the CLI ``db gc`` and the MCP ``db`` tool.

    - The cutoff uses ``now_iso()`` format (``%Y-%m-%dT%H:%M:%SZ``,
      UTC) — ``datetime('now')``'s space-separated local form never matches.
      The comparison is ``<=``: both sides truncate to whole seconds, so a
      strict ``<`` would drop assets superseded within the same second as
      the call (``--days 0`` must mean "collect everything eligible").
    - Live-location guard — flags alone are not trusted; an asset with
      a non-gone location is never collected.
    - Dry-run and real runs share one output shape; ``rows`` is the
      per-table pre-check count of what the delete cascades.
    - Negative ``days`` rejected (both surfaces).
    FK cascades cover locations/asset_tags/work_parts/relations/rights/
    provenance/texts/collection_assets/optimize_proposals; scan_state and
    the contentless FTS are deleted explicitly."""
    if days < 0:
        raise ValueError(f"days must be >= 0, got {days}")
    rows = conn.execute(
        """SELECT asset_id FROM assets
            WHERE status='missing' AND lifecycle='superseded'
              AND last_seen IS NOT NULL
              AND last_seen <= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?)
              AND NOT EXISTS (SELECT 1 FROM locations l
                               WHERE l.asset_id=assets.asset_id
                                 AND l.note IS NOT 'gone')""",
        (f"-{days} days",),
    ).fetchall()
    ids = [r["asset_id"] for r in rows]
    rows_will_delete: dict = {}
    if ids:
        q = ",".join("?" * len(ids))
        for t in ("locations", "asset_tags", "work_parts", "rights", "provenance",
                  "texts", "collection_assets", "optimize_proposals", "scan_state",
                  "asset_vecs"):
            rows_will_delete[t] = conn.execute(
                f"SELECT COUNT(*) FROM {t} WHERE asset_id IN ({q})", ids
            ).fetchone()[0]
        rows_will_delete["relations"] = conn.execute(
            f"SELECT COUNT(*) FROM relations WHERE src_id IN ({q}) OR dst_id IN ({q})",
            ids + ids,
        ).fetchone()[0]
        rows_will_delete["assets_fts"] = len(ids)
        rows_will_delete["assets_desc_fts"] = conn.execute(
            f"SELECT COUNT(*) FROM assets_desc_fts WHERE rowid IN "
            f"({','.join('?' * len(ids))})", ids).fetchone()[0]
        rows_will_delete["assets_body_fts"] = conn.execute(
            f"SELECT COUNT(*) FROM assets_body_fts WHERE rowid IN "
            f"({','.join('?' * len(ids))})", ids).fetchone()[0]
    if not dry_run and ids:
        q = ",".join("?" * len(ids))
        conn.execute(f"DELETE FROM scan_state WHERE asset_id IN ({q})", ids)
        conn.execute(f"DELETE FROM asset_vecs WHERE asset_id IN ({q})", ids)
        conn.execute(f"DELETE FROM assets_fts WHERE rowid IN ({q})", ids)
        conn.execute(f"DELETE FROM assets_desc_fts WHERE rowid IN ({q})", ids)
        conn.execute(f"DELETE FROM assets_body_fts WHERE rowid IN ({q})", ids)
        conn.execute(f"DELETE FROM assets WHERE asset_id IN ({q})", ids)
        conn.commit()
    result = {"collected": len(ids), "dry_run": dry_run, "days": days,
              "rows": rows_will_delete}
    if dry_run:
        result["asset_ids"] = ids[:100]
    return result


def check_fts(conn: sqlite3.Connection) -> dict:
    """DB<->FTS drift audit — per tag, compare the asset_tags count
    against the FTS tags_text hit count, plus the row-count delta. The two
    adopt paths refreshed FTS AFTER their commit; the CLI's connection
    close rolled those refreshes back, leaving 82 tags / 118 rows (and 32
    descriptions) unsearchable for English terms — CJK still matched via
    the texts.body LIKE fallback, so the drift was invisible in queries.
    ~0.5 s on 131k pairs / 3.5k tags. Remediation: `ae db reindex-fts`."""
    drift = []
    overmatched = 0
    tags_total = 0
    for r in conn.execute(
        """SELECT t.name, COUNT(*) AS n FROM asset_tags at
             JOIN tags t ON t.tag_id=at.tag_id GROUP BY t.tag_id"""
    ):
        tags_total += 1
        hit = conn.execute(
            "SELECT COUNT(*) FROM assets_fts WHERE assets_fts MATCH ?",
            (f'tags_text:"{r["name"].replace(chr(34), chr(34) * 2)}"',),
        ).fetchone()[0]
        if hit < r["n"]:
            # missing pairs — the drift the audit exists for
            drift.append({"tag": r["name"], "asset_tags": r["n"], "fts": hit})
        elif hit > r["n"]:
            # token over-match, not drift: a tag like "plate" phrase-matches
            # every "plate-preview" tag once tokenized — counted, not alarmed
            overmatched += 1
    assets_n = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    fts_rows = conn.execute("SELECT COUNT(*) FROM assets_fts").fetchone()[0]
    out = {"tags_total": tags_total, "tags_drifted": len(drift),
           "rows_drifted": sum(d["asset_tags"] - d["fts"] for d in drift),
           "tags_overmatched": overmatched,
           "assets": assets_n, "fts_rows": fts_rows,
           "row_delta": assets_n - fts_rows}
    if drift or out["row_delta"]:
        out["drift"] = sorted(drift, key=lambda d: -(d["asset_tags"] - d["fts"]))[:50]
        out["hint"] = "ae db reindex-fts"
    # The two bigram indexes get the same audit (the drift-incident
    # class: a refresh that never committed leaves rows unsearchable
    # silently — CJK still matched via LIKE, so queries never showed
    # the hole).
    # Row-count delta plus a sampled membership check (a row that exists
    # but whose content no longer MATCHes is the subtler drift).
    for tbl, name, exp_ids in (
        ("assets_desc_fts", "desc",
         """SELECT asset_id FROM assets WHERE
               json_extract(meta,'$.manifest_desc') IS NOT NULL
               OR json_extract(meta,'$.okf') IS NOT NULL"""),
        ("assets_body_fts", "body",
         # The index skips whitespace-only bodies (bigram_tokens().strip()
         # empties) — trim() only cuts the ENDS, so strip every whitespace
         # char here or the audit cries drift on 1,106 empty-looking docs
         "SELECT asset_id FROM texts WHERE body IS NOT NULL "
         "AND length(replace(replace(replace(replace(body, ' ', ''), "
         "char(10), ''), char(9), ''), char(13), '')) > 0"),
    ):
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (tbl,)).fetchone()
        if not has:
            out[f"{name}_rows"] = None
            continue
        have = {r[0] for r in conn.execute(f"SELECT rowid FROM {tbl}")}
        rows = len(have)
        expected = [r[0] for r in conn.execute(exp_ids)]
        missing = [aid for aid in expected if aid not in have]
        out[f"{name}_rows"] = rows
        out[f"{name}_expected"] = len(expected)
        out[f"{name}_missing"] = len(missing)
        if missing:
            out.setdefault("hint", "ae db reindex-fts")
            out.setdefault(f"{name}_sample", missing[:10])
    return out


def add_tag_alias(conn: sqlite3.Connection, alias: str, target: str) -> int:
    """Intern an alias resolving to an existing tag (target: display name or
    another alias). The read paths (resolve_tag_ids/remove_tag/search) already
    honour aliases — this is the missing management entry."""
    ids = resolve_tag_ids(conn, target)
    if not ids:
        raise ValueError(
            f"unknown tag: {target!r} (intern it via 'ae tag add' first, "
            f"or point at an existing tag)")
    conn.execute(
        """INSERT INTO tag_aliases(alias_norm, tag_id, source) VALUES(?,?,?)
           ON CONFLICT(alias_norm) DO UPDATE SET tag_id=excluded.tag_id,
             source=excluded.source""",
        (norm_tag(alias), ids[0], "manual"),
    )
    return ids[0]


def remove_tag_alias(conn: sqlite3.Connection, alias: str) -> int:
    return conn.execute(
        "DELETE FROM tag_aliases WHERE alias_norm=?", (norm_tag(alias),)
    ).rowcount


def list_tag_aliases(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT ta.alias_norm, ta.tag_id, t.name, t.namespace, ta.source
             FROM tag_aliases ta JOIN tags t ON t.tag_id=ta.tag_id
            ORDER BY ta.alias_norm""")]


def add_tag_parent(conn: sqlite3.Connection, child: str, parent: str) -> None:
    """Declarative parent hint (child is-a parent). Storage + management only
    — no inheritance semantics are inferred at query time yet."""
    cids = resolve_tag_ids(conn, child)
    pids = resolve_tag_ids(conn, parent)
    if not cids:
        raise ValueError(f"unknown tag: {child!r}")
    if not pids:
        raise ValueError(f"unknown parent tag: {parent!r}")
    if cids[0] == pids[0]:
        raise ValueError("a tag cannot be its own parent")
    conn.execute(
        "INSERT OR IGNORE INTO tag_parents(parent_id, child_id) VALUES(?,?)",
        (pids[0], cids[0]),
    )


def remove_tag_parent(conn: sqlite3.Connection, child: str, parent: str) -> int:
    cids = resolve_tag_ids(conn, child)
    pids = resolve_tag_ids(conn, parent)
    if not cids or not pids:
        return 0
    return conn.execute(
        "DELETE FROM tag_parents WHERE parent_id=? AND child_id=?",
        (pids[0], cids[0]),
    ).rowcount


def list_tag_parents(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT tp.parent_id, tp.child_id,
                  pc.name AS parent_name, pc.namespace AS parent_namespace,
                  cc.name AS child_name, cc.namespace AS child_namespace
             FROM tag_parents tp
             JOIN tags pc ON pc.tag_id=tp.parent_id
             JOIN tags cc ON cc.tag_id=tp.child_id
            ORDER BY tp.parent_id, tp.child_id""")]


def add_tag(conn: sqlite3.Connection, asset_id: int, name: str, source: str = "manual",
            note: str | None = None, namespace: str | None = None) -> int:
    """Attach a tag; source priority manual > rule > manifest > scan (never downgrades)."""
    tag_id = ensure_tag(conn, name, namespace)
    row = conn.execute(
        "SELECT source FROM asset_tags WHERE asset_id=? AND tag_id=?", (asset_id, tag_id)
    ).fetchone()
    if row is not None:
        if SOURCE_RANK.get(row["source"], 0) >= SOURCE_RANK.get(source, 0):
            return tag_id
        conn.execute(
            "UPDATE asset_tags SET source=?, note=COALESCE(?, note) WHERE asset_id=? AND tag_id=?",
            (source, note, asset_id, tag_id),
        )
        return tag_id
    conn.execute(
        "INSERT INTO asset_tags(asset_id, tag_id, source, note) VALUES(?,?,?,?)",
        (asset_id, tag_id, source, note),
    )
    return tag_id


def remove_tag(conn: sqlite3.Connection, asset_id: int, name: str) -> int:
    ns, local = split_tag(name)
    norm = norm_tag(local)
    cur = conn.execute(
        """DELETE FROM asset_tags WHERE asset_id=? AND tag_id IN (
               SELECT tag_id FROM tags WHERE namespace=? AND norm=?
               UNION
               SELECT tag_id FROM tag_aliases WHERE alias_norm IN (?, ?))""",
        (asset_id, ns, norm, norm_tag(name), norm),
    )
    return cur.rowcount


def resolve_tag_ids(conn: sqlite3.Connection, name: str) -> list[int]:
    """Tag ids a display tag resolves to (direct intern + aliases)."""
    ns, local = split_tag(name)
    norm = norm_tag(local)
    ids = [
        r["tag_id"]
        for r in conn.execute(
            "SELECT tag_id FROM tags WHERE namespace=? AND norm=?", (ns, norm)
        )
    ]
    ids += [
        r["tag_id"]
        for r in conn.execute(
            "SELECT tag_id FROM tag_aliases WHERE alias_norm IN (?, ?)", (norm_tag(name), norm)
        )
    ]
    return sorted(set(ids))


def tags_of(conn: sqlite3.Connection, asset_id: int) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            """SELECT t.tag_id, t.name, t.namespace, at.source, at.note
                 FROM asset_tags at JOIN tags t ON t.tag_id=at.tag_id
                WHERE at.asset_id=? ORDER BY t.namespace, t.name""",
            (asset_id,),
        )
    ]