"""Session journal — asset events against user purpose.

pi journals the conversation; the engine journals the asset events of
the conversation, plus a pointer
back to it (``harness`` / ``harness_session_id`` — metadata the agent
supplies when it knows them, never a coupling: nothing reads a harness's
log files).

Two tables (``sessions``, ``asset_events``), four hooks:

* deposit  — ``importer.import_paths`` (every funnel: CLI import, MCP
  import, ``fetch``, relocation) — op is ``import``; a fetch's origin is
  told by its provenance row.
* extract  — ``importer.checkout_paths``.
* read     — ``search.asset_bundle`` (get/preview), recorded ONLY when a
  session is already active — no implicit open, no noise.
* note     — ``session note`` on demand: the "在储存之前做了什么" entries.

Active-session resolution: explicit ref > ``AE_SESSION`` env > newest
open. The deposit/extract hooks open one implicitly (project = cwd) when
none is active; ``note``/``annotate`` do too. ``record_event`` never
commits (hook-safe: the caller's transaction covers it); the standalone
verbs (open/note/close/annotate) commit themselves.

Event ``source``: ``agent`` for hook-recorded events, ``user`` for
explicit note/annotate writes.
"""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time

from . import db as dbmod
from .model import tag_display

# Crockford base32 minus i/l/o/u — the uid alphabet (10 digits + 22 letters
# = 32 symbols; the letter set MUST stay 32 total or t % 32 indexes past it).
_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


def new_uid() -> str:
    """15 chars, ulid-ish: 10 base32 chars of ms-since-epoch (time-
    sortable) + 5 random (32^5 — a 3-char tail collided ~1% of runs
    at 20 draws within one millisecond)."""
    t = int(time.time() * 1000)
    chars = ""
    for _ in range(10):
        chars = _ALPHABET[t % 32] + chars
        t //= 32
    return chars + "".join(secrets.choice(_ALPHABET) for _ in range(5))


# ------------------------------------------------------------------ resolution

def _fetch(conn: sqlite3.Connection, ref) -> sqlite3.Row | None:
    """uid or session_id -> row."""
    if ref is None:
        return None
    if isinstance(ref, int) or str(ref).isdigit():
        r = conn.execute("SELECT * FROM sessions WHERE session_id=?",
                         (int(ref),)).fetchone()
        if r is not None:
            return r
    return conn.execute(
        "SELECT * FROM sessions WHERE session_uid=?", (str(ref),)).fetchone()


def resolve(conn: sqlite3.Connection, ref=None) -> sqlite3.Row | None:
    """An explicit ref is STRICT — `close 999` with a bogus
    ref must error, not silently fall through to the active session and
    seal provenance on the wrong boundary (the old fallback answered
    exit 0 *and* reported which session it changed, so the wrong write
    was invisible). ref None -> AE_SESSION env > newest open."""
    if ref is not None:
        return _fetch(conn, ref)
    env = os.environ.get("AE_SESSION")
    if env:
        r = _fetch(conn, env)
        if r is not None:
            return r
    return conn.execute(
        "SELECT * FROM sessions WHERE status='open' "
        "ORDER BY session_id DESC LIMIT 1").fetchone()


def resolve_or_open(conn: sqlite3.Connection, ref=None,
                    project: str | None = None,
                    allow_closed: bool = False) -> sqlite3.Row:
    """The hook helper: the resolved session, or a fresh implicit one
    (project = cwd unless given). Commits the new row (open_session
    does); the events recorded under it ride the caller's transaction.
    An explicit ref that does not resolve is an error, not a fallback
   ."""
    r = resolve(conn, ref)
    if r is not None:
        # An explicit ref onto a CLOSED session is a post-hoc
        # append — the seal boundary. Error unless the
        # caller opts in (note/annotate are explicit user intent and
        # pass allow_closed; import/checkout/fetch carry --allow-closed).
        if (ref is not None and r["status"] == "closed"
                and not allow_closed):
            raise ValueError(
                f"session {r['session_uid']} is closed — pass "
                f"--allow-closed to append, or use the active session")
        return r
    if ref is not None:
        raise ValueError(
            f"no such session: {ref} — ae session list --status open")
    open_session(conn, project=project or os.getcwd())
    return resolve(conn)


# ------------------------------------------------------------------ verbs

def _counts(conn: sqlite3.Connection, session_id: int) -> dict:
    r = conn.execute(
        """SELECT kind, COUNT(*) AS n FROM asset_events
            WHERE session_id=? GROUP BY kind""", (session_id,)).fetchall()
    return {row["kind"]: row["n"] for row in r}


def open_session(conn: sqlite3.Connection, project: str | None = None,
                 harness: str | None = None,
                 harness_session_id: str | None = None,
                 purpose: str | None = None,
                 uid: str | None = None,
                 allow_multiple: bool = False,
                 test: bool = False,
                 synthetic: bool = False) -> dict:
    """A second `open` for a project that already has one open
    is a forgotten close or a retry — both silently steal the next
    events (the write path resolves to the NEWEST open). Guard unless
    --allow-multiple (parallel agents disambiguate via AE_SESSION)."""
    key = os.path.normpath(project or os.getcwd())
    if not allow_multiple:
        for r in conn.execute(
                "SELECT session_uid, project FROM sessions "
                "WHERE status='open'"):
            if os.path.normpath(r["project"] or "") == key:
                raise ValueError(
                    f"a session is already open for this project: "
                    f"{r['session_uid']} — close it, or pass "
                    f"--allow-multiple for parallel agents")
    meta: dict = {}
    if test:
        meta["test"] = True
    if synthetic:
        meta["synthetic"] = True
    row_id = conn.execute(
        """INSERT INTO sessions(session_uid, project, harness,
                                harness_session_id, purpose, status,
                                opened_at, meta)
           VALUES(?,?,?,?,?,'open',?,?)""",
        (uid or new_uid(), project or os.getcwd(), harness,
         harness_session_id, purpose, dbmod.now_iso(),
         json.dumps(meta) if meta else None)).lastrowid
    conn.commit()
    return dict(_fetch(conn, row_id))


def close_session(conn: sqlite3.Connection, ref=None) -> dict | None:
    row = resolve(conn, ref)
    if row is None:
        return None
    if row["status"] != "closed":
        conn.execute("UPDATE sessions SET status='closed', closed_at=? "
                     "WHERE session_id=?", (dbmod.now_iso(), row["session_id"]))
        conn.commit()
    return dict(_fetch(conn, row["session_id"]))


def note_session(conn: sqlite3.Connection, ref, text: str) -> dict | None:
    """A kind=note event — the '在储存之前做了什么' entry. Implicit open
    when no session resolves (an explicit note command is intent enough).
    A closed ref is allowed: an explicit note on a sealed session is
    user intent, not a hook."""
    row = resolve_or_open(conn, ref, allow_closed=True)
    record_event(conn, "note", session=row, purpose_note=text, source="user")
    conn.commit()
    return dict(row)


def annotate_session(conn: sqlite3.Connection, ref, purpose: str | None = None,
                     note: str | None = None,
                     test: bool | None = None,
                     synthetic: bool | None = None) -> dict | None:
    """`test=True` marks a verification session: the coverage
    probe, the export and the backtest exclude it; `test=False` unmarks.
    `synthetic` marks a SIMULATED session (the v1 training plan's
    virtual user): same exclusion set — it never enters the gate, the
    dev/holdout split, or the promotion count (the sim lives in its own
    db; the mark is the belt-and-braces when one leaks)."""
    row = resolve_or_open(conn, ref, allow_closed=True)
    if test is not None or synthetic is not None:
        try:
            meta = json.loads(row["meta"] or "{}")
        except (ValueError, TypeError):
            meta = {}
        for key, val in (("test", test), ("synthetic", synthetic)):
            if val is not None:
                if val:
                    meta[key] = True
                else:
                    meta.pop(key, None)
        conn.execute("UPDATE sessions SET meta=? WHERE session_id=?",
                     (json.dumps(meta) if meta else None, row["session_id"]))
    if purpose is not None:
        conn.execute("UPDATE sessions SET purpose=? WHERE session_id=?",
                     (purpose, row["session_id"]))
        # Backfill — events written while the session had no
        # purpose inherit it now (record_event inherits at write time;
        # this closes the gaps queue retroactively)
        conn.execute(
            "UPDATE asset_events SET purpose_note=? "
            "WHERE session_id=? AND (purpose_note IS NULL OR purpose_note='')",
            (purpose, row["session_id"]))
    if note is not None:
        record_event(conn, "note", session=row, purpose_note=note, source="user")
    conn.commit()
    return dict(_fetch(conn, row["session_id"]))


def annotate_event(conn: sqlite3.Connection, event_id: int,
                   purpose: str) -> dict:
    """The event-level repair path — gaps lists the events,
    annotate --event fills one. Strict: a bogus event id errors."""
    e = conn.execute("SELECT event_id FROM asset_events WHERE event_id=?",
                     (event_id,)).fetchone()
    if e is None:
        raise ValueError(f"no such event: {event_id}")
    conn.execute("UPDATE asset_events SET purpose_note=? WHERE event_id=?",
                 (purpose, event_id))
    conn.commit()
    return {"event_id": event_id, "purpose_note": purpose}


# ------------------------------------------------------------------ events

def tag_snapshot(conn: sqlite3.Connection, asset_id: int) -> list[str]:
    """The asset's tags at event time (ns:name when namespaced) — so
    'what did it contain when it entered' survives later retagging."""
    rows = conn.execute(
        """SELECT t.name, t.namespace FROM tags t
            JOIN asset_tags at ON at.tag_id = t.tag_id
           WHERE at.asset_id=? ORDER BY t.name""", (asset_id,)).fetchall()
    return [tag_display(r["namespace"], r["name"]) for r in rows]


def record_event(conn: sqlite3.Connection, kind: str, op: str | None = None,
                 asset_id: int | None = None, detail: dict | None = None,
                 purpose_note: str | None = None, source: str = "agent",
                 session=None, implicit: bool = True) -> int | None:
    """One journal event. ``session``: a Row (hook path), a ref, or None
    (resolve). ``implicit=False`` = read semantics: record only when a
    session is already active. Never commits — the caller's transaction
    covers it (import/checkout commit after the loop; the get hook
    commits its own read branch). Returns event_id, or None when nothing
    was recorded (read with no active session)."""
    if isinstance(session, sqlite3.Row):
        row = session
    elif session is not None:
        # An explicit --session ref is strict — a bad one
        # errors instead of silently opening a fresh session
        row = resolve_or_open(conn, session)
    else:
        row = resolve(conn)
        if row is None and implicit:
            row = resolve_or_open(conn)
    if row is None:
        return None
    # A deposit/extract/read without its own --purpose inherits
    # the session's, marked — one forgotten flag no longer opens a
    # permanent event-level gap
    if purpose_note is None and row["purpose"]:
        purpose_note = row["purpose"]
        detail = {**(detail or {}), "purpose_inherited": True}
    cur = conn.execute(
        """INSERT INTO asset_events(session_id, asset_id, kind, op, detail,
                                    purpose_note, source, created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (row["session_id"], asset_id, kind, op,
         json.dumps(detail, ensure_ascii=False) if detail is not None else None,
         purpose_note, source, dbmod.now_iso()))
    return cur.lastrowid


# ------------------------------------------------------------------ queries

def _event_row(conn: sqlite3.Connection, e: sqlite3.Row) -> dict:
    d = {
        "event_id": e["event_id"], "kind": e["kind"], "op": e["op"],
        "created_at": e["created_at"], "purpose_note": e["purpose_note"],
        "source": e["source"], "asset_id": e["asset_id"],
    }
    if e["detail"]:
        try:
            d["detail"] = json.loads(e["detail"])
        except (ValueError, TypeError):
            d["detail"] = e["detail"]
    if e["asset_id"] is not None:
        a = conn.execute(
            "SELECT ext, width, height FROM assets WHERE asset_id=?",
            (e["asset_id"],)).fetchone()
        path = dbmod.primary_path(conn, e["asset_id"])
        d["asset"] = os.path.basename(path) if path else str(e["asset_id"])
        d["path"] = path
        if a is not None:
            d["ext"], d["width"], d["height"] = a["ext"], a["width"], a["height"]
        if d["kind"] in ("deposit",) and isinstance(d.get("detail"), dict):
            d["tags"] = d["detail"].get("tags") or []
    return d


def list_sessions(conn: sqlite3.Connection, project: str | None = None,
                  since: str | None = None,
                  status: str | None = None) -> list[dict]:
    sql = "SELECT * FROM sessions WHERE 1=1"
    args: list = []
    if project:
        sql += " AND project LIKE ?"
        args.append(f"%{project}%")
    if since:
        sql += " AND opened_at >= ?"
        args.append(since)
    if status:
        sql += " AND status=?"
        args.append(status)
    sql += " ORDER BY session_id DESC"
    out = []
    for row in conn.execute(sql, args):
        d = dict(row)
        d.update(_counts(conn, row["session_id"]))
        out.append(d)
    return out


def show(conn: sqlite3.Connection, ref, include_reads: bool = False) -> dict | None:
    """An explicit ref is strict (no fall-through to active).
    `read` events hide by default — a long session's timeline
    is its deposits and extracts; --all brings the reads back."""
    row = _fetch(conn, ref) if ref is not None else resolve(conn)
    if row is None:
        return None
    events = [_event_row(conn, e) for e in conn.execute(
        """SELECT * FROM asset_events WHERE session_id=?
            ORDER BY event_id""", (row["session_id"],))]
    if not include_reads:
        events = [e for e in events if e["kind"] != "read"]
    # Recommend rows carry their resolution — the decision
    # moment's readable view (status, accepted ids, negatives count)
    from . import recommend as rec_mod  # deferred: recommend imports session
    for e in events:
        if e["kind"] == "recommend" and isinstance(e.get("detail"), dict):
            st = rec_mod.resolve_recommend(
                conn, {"event_id": e["event_id"],
                       "session_id": row["session_id"],
                       "detail": e["detail"]})
            e["resolution"] = {"status": st["status"],
                               "accepted": st["accepted"],
                               "negatives": len(st["negatives"])}
    d = dict(row)
    d.update(_counts(conn, row["session_id"]))
    return {"session": d, "events": events}


def session_assets(conn: sqlite3.Connection, ref) -> dict | None:
    row = _fetch(conn, ref) if ref is not None else resolve(conn)
    if row is None:
        return None
    assets: dict[int, dict] = {}
    for e in conn.execute(
            """SELECT * FROM asset_events WHERE session_id=?
                AND asset_id IS NOT NULL AND kind IN ('deposit','extract')
               ORDER BY event_id""", (row["session_id"],)):
        aid = e["asset_id"]
        if aid not in assets:
            path = dbmod.primary_path(conn, aid)
            a = conn.execute(
                "SELECT ext, width, height, category FROM assets WHERE asset_id=?",
                (aid,)).fetchone()
            snap: list[str] = []
            if e["detail"]:
                try:
                    snap = json.loads(e["detail"]).get("tags") or []
                except (ValueError, TypeError):
                    pass
            assets[aid] = {
                "asset_id": aid,
                "asset": os.path.basename(path) if path else str(aid),
                "path": path,
                "ext": a["ext"] if a else None,
                "width": a["width"] if a else None,
                "height": a["height"] if a else None,
                "category": a["category"] if a else None,
                "tags_snapshot": snap,
                "deposited": False, "extracted": False, "events": 0,
            }
        assets[aid]["events"] += 1
        if e["kind"] == "deposit":
            assets[aid]["deposited"] = True
        else:
            assets[aid]["extracted"] = True
    d = dict(row)
    d.update(_counts(conn, row["session_id"]))
    return {"session": d, "assets": list(assets.values())}


def touched(conn: sqlite3.Connection, ref) -> dict | None:
    """Reverse: everything the journal knows about one asset — which
    sessions, purposes, directions."""
    from . import search as search_mod  # deferred: search imports session

    aid = ref if isinstance(ref, int) else search_mod.resolve_ref(conn, ref)
    if aid is None:
        return None
    path = dbmod.primary_path(conn, aid)
    out = []
    for e in conn.execute(
            """SELECT e.*, s.session_uid, s.project, s.purpose, s.status
                 FROM asset_events e JOIN sessions s ON s.session_id=e.session_id
                WHERE e.asset_id=? ORDER BY e.event_id""", (aid,)):
        out.append({
            "event_id": e["event_id"], "kind": e["kind"], "op": e["op"],
            "created_at": e["created_at"], "purpose_note": e["purpose_note"],
            "source": e["source"], "session_uid": e["session_uid"],
            "project": e["project"], "session_purpose": e["purpose"],
            "session_status": e["status"],
        })
    return {"asset_id": aid, "asset": os.path.basename(path) if path else str(aid),
            "events": out}


def gaps(conn: sqlite3.Connection, project: str | None = None,
         since: str | None = None) -> dict:
    """The ask-user queue: sessions without a purpose, and the deposit/
    extract events that would gain one — with the event DETAIL.
    Gaps you can repair via `annotate --event <id> --purpose`,
    not just count). Absence is a visible state, not a silent hole."""
    s_sql = """SELECT * FROM sessions
                WHERE (purpose IS NULL OR purpose='')"""
    s_args: list = []
    e_sql = """SELECT e.event_id, e.session_id, e.kind, e.op, e.asset_id,
                      e.created_at, s.session_uid, s.project
                 FROM asset_events e JOIN sessions s ON s.session_id=e.session_id
                WHERE e.kind IN ('deposit','extract')
                  AND (e.purpose_note IS NULL OR e.purpose_note='')"""
    e_args: list = []
    if project:
        s_sql += " AND project LIKE ?"
        e_sql += " AND s.project LIKE ?"
        s_args.append(f"%{project}%")
        e_args.append(f"%{project}%")
    if since:
        s_sql += " AND opened_at >= ?"
        e_sql += " AND e.created_at >= ?"
        s_args.append(since)
        e_args.append(since)
    out = []
    for row in conn.execute(s_sql + " ORDER BY session_id", s_args):
        d = dict(row)
        d.update(_counts(conn, row["session_id"]))
        out.append(d)
    events = []
    for e in conn.execute(e_sql + " ORDER BY e.event_id", e_args):
        d = {
            "event_id": e["event_id"], "session_uid": e["session_uid"],
            "project": e["project"], "kind": e["kind"], "op": e["op"],
            "asset_id": e["asset_id"], "created_at": e["created_at"],
        }
        if e["asset_id"] is not None:
            path = dbmod.primary_path(conn, e["asset_id"])
            d["asset"] = os.path.basename(path) if path else str(e["asset_id"])
        events.append(d)
    return {"sessions": out, "events": events,
            "events_without_purpose": len(events)}


def find(conn: sqlite3.Connection, text: str) -> list[dict]:
    """LIKE search over the purpose side — ``sessions.purpose`` and
    event ``purpose_note``. The journal is hundreds of rows a year; LIKE
    is instant and the pi analogy ("FTS the log") would be dead weight
    here. Returns the matching sessions, newest first, each with
    ``note_matches`` (events whose purpose_note matched)."""
    pat = f"%{text}%"
    rows = conn.execute(
        """SELECT s.session_uid, s.project, s.purpose, s.status, s.opened_at,
                  (SELECT COUNT(*) FROM asset_events e
                    WHERE e.session_id = s.session_id
                      AND e.purpose_note LIKE ?) AS note_matches
             FROM sessions s
            WHERE s.purpose LIKE ?
               OR EXISTS (SELECT 1 FROM asset_events e
                           WHERE e.session_id = s.session_id
                             AND e.purpose_note LIKE ?)
            ORDER BY s.opened_at DESC""",
        (pat, pat, pat)).fetchall()
    return [dict(r) for r in rows]


def journal_stats(conn: sqlite3.Connection) -> dict:
    """The doctor line: does the journal exist, is anything in it, and
    which session would auto-resolve."""
    has = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'"
    ).fetchone()
    if not has:
        return {"sessions": 0, "open": 0, "events": 0, "active": None}
    active = resolve(conn)
    return {
        "sessions": conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
        "open": conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE status='open'").fetchone()[0],
        "events": conn.execute("SELECT COUNT(*) FROM asset_events").fetchone()[0],
        "active": active["session_uid"] if active is not None else None,
    }