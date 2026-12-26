"""Root walk: scan_state cache, sha256 identity, hardlink merge.

Per root: os.walk (followlinks=False), skip dirs ``.git node_modules
__pycache__ .venv venv .ts .TagStudio .ae thumbs`` + ``.aeignore``
(gitignore-style) + ``.DS_Store``; skip zero-byte files.
Unchanged files (inode+size+mtime_ns) hit scan_state and skip hashing.
New/changed files hash (sha256) and upsert assets by sha256 — hardlinks
collapse to one asset with N locations. is_primary: a location under a
``library/`` path segment (the curated copy) wins, else first inserted.

In-place content change (P0-4): when a path's file hashes to a *different*
asset than the location currently occupying that path, the stale location is
deleted (one path -> exactly one live location) and the old asset goes
``status='missing'`` if it loses its last location; ``summary.superseded``
counts them.

Root self-heal (P0-5): the scan_state fast path relinks ``root_id`` when a
root was removed and re-added, so ``--root`` filters / sidecars / the missing
pass recover on the next scan.

scan_state commits every 500 files (P2-16) — interrupted scans resume.

A missing-file pass marks locations ``note='gone'`` and assets with no live
location ``status='missing'`` (TagStudio unlinked model).
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from dataclasses import asdict, dataclass

from . import classify as classify_mod
from . import extract as extract_mod
from . import search as search_mod
from .db import now_iso

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv",
             ".ts", ".TagStudio", ".ae", "thumbs"}
SKIP_FILES = {".DS_Store", ".aeignore", ".gitignore"}
HASH_CHUNK = 1 << 20
IGNORE_NAME = ".aeignore"


@dataclass
class ScanSummary:
    scanned: int = 0
    hashed: int = 0
    new: int = 0
    updated: int = 0  # existing assets gaining/refreshing a location (not new files)
    unchanged: int = 0
    missing: int = 0
    unreadable: int = 0  # dangling symlinks / vanished files (lstat ok, open fails)
    superseded: int = 0  # stale locations dropped when a path's content changed
    reextracted: int = 0  # unchanged files whose extractor re-ran (--reextract)


COMMIT_EVERY = 500  # P2-16: scan_state lands every N files (interrupt-resumable)


# ------------------------------------------------------------------ .aeignore matcher

def _glob_to_rx(pat: str) -> str:
    out = []
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "*":
            if pat[i + 1: i + 2] == "*":
                i += 2
                if pat[i: i + 1] == "/":
                    i += 1
                    out.append("(?:.*/)?")
                else:
                    out.append(".*")
            else:
                out.append("[^/]*")
                i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = pat.find("]", i + 1)
            if j < 0:
                out.append(re.escape("["))
                i += 1
            else:
                inner = pat[i + 1: j]
                if inner.startswith("!"):
                    inner = "^" + inner[1:]
                out.append("[" + inner + "]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


class Ignore:
    """gitignore-style matcher compiled from .aeignore lines."""

    def __init__(self, rules: list[tuple[bool, re.Pattern, bool]]):
        self.rules = rules

    @classmethod
    def from_file(cls, path: str) -> Ignore:
        rules: list[tuple[bool, re.Pattern, bool]] = []
        try:
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError:
            return cls(rules)
        for raw in lines:
            pat = raw.strip()
            if not pat or pat.startswith("#"):
                continue
            negate = pat.startswith("!")
            if negate:
                pat = pat[1:]
            dir_only = pat.endswith("/")
            pat = pat.rstrip("/")
            if not pat:
                continue
            body = _glob_to_rx(pat)
            rx = ("^" + body + "$") if "/" in pat else ("^(?:.*/)?" + body + "$")
            rules.append((negate, re.compile(rx), dir_only))
        return cls(rules)

    def ignored(self, rel: str, is_dir: bool) -> bool:
        result = False
        for negate, rx, dir_only in self.rules:
            if dir_only and not is_dir:
                continue
            if rx.match(rel):
                result = not negate
        return result


# ------------------------------------------------------------------ scan

def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(HASH_CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _roots_map(conn: sqlite3.Connection) -> dict[int, tuple[str, str]]:
    return {
        r["root_id"]: (r["name"], r["path"])
        for r in conn.execute("SELECT root_id, name, path FROM roots")
    }


def _recompute_primary(conn: sqlite3.Connection, asset_id: int,
                       roots: dict[int, tuple[str, str]]) -> None:
    rows = conn.execute(
        "SELECT location_id, path, root_id FROM locations WHERE asset_id=?",
        (asset_id,),
    ).fetchall()
    if not rows:
        return

    def score(r) -> tuple[int, int]:
        # Canonical-copy heuristic (no root-name hardcoding): a location
        # under a ``library/`` path segment wins; else first inserted.
        return (
            0 if (os.sep + "library" + os.sep) in r["path"] else 1,
            r["location_id"],
        )

    best = min(rows, key=score)
    conn.execute("UPDATE locations SET is_primary=0 WHERE asset_id=?", (asset_id,))
    conn.execute("UPDATE locations SET is_primary=1 WHERE location_id=?", (best["location_id"],))


def _process_file(conn: sqlite3.Connection, root: dict, root_name: str, rel: str,
                  abspath: str, st: os.stat_result, rehash: bool, reextract: bool,
                  summary: ScanSummary, roots: dict[int, tuple[str, str]]) -> None:
    now = now_iso()
    ext = os.path.splitext(rel)[1].lower()
    path = abspath
    row = conn.execute("SELECT * FROM scan_state WHERE path=?", (path,)).fetchone()
    hit = (
        row is not None
        and not rehash
        and row["inode"] == st.st_ino
        and row["size"] == st.st_size
        and row["mtime_ns"] == st.st_mtime_ns
    )
    if hit:
        summary.unchanged += 1
        if row["root_id"] != root["root_id"]:
            # P0-5 self-heal: root was removed and re-added — relink this path
            conn.execute("UPDATE scan_state SET root_id=? WHERE path=?",
                         (root["root_id"], path))
            conn.execute("UPDATE locations SET root_id=? WHERE path=?",
                         (root["root_id"], path))
        if row["asset_id"]:
            conn.execute("UPDATE assets SET last_seen=? WHERE asset_id=?", (now, row["asset_id"]))
        conn.execute("UPDATE locations SET note=NULL WHERE path=? AND note='gone'", (path,))
        if row["asset_id"]:
            conn.execute(
                "UPDATE assets SET status='ok' WHERE asset_id=? AND status='missing'",
                (row["asset_id"],),
            )
        conn.execute("UPDATE scan_state SET scanned_at=? WHERE path=?", (now, path))
        if reextract and row["asset_id"]:
            # --reextract: unchanged files normally skip extraction (it runs
            # only on new/changed files) — assets scanned before an extractor
            # existed (or a drop-in was fixed) would never get dims/text.
            extract_mod.extract_asset(conn, row["asset_id"], path, ext)
            search_mod.upsert_fts_row(conn, row["asset_id"])
            summary.reextracted += 1
        return

    try:
        sha = sha256_file(path)
    except OSError:
        # dangling symlink / vanished between lstat and open
        summary.unreadable += 1
        return
    summary.hashed += 1
    arow = conn.execute("SELECT asset_id FROM assets WHERE sha256=?", (sha,)).fetchone()
    is_new = arow is None
    if is_new:
        cur = conn.execute(
            """INSERT INTO assets(sha256, bytes, ext, mtime_ns, first_seen, last_seen)
               VALUES(?,?,?,?,?,?)""",
            (sha, st.st_size, ext, st.st_mtime_ns, now, now),
        )
        asset_id = cur.lastrowid
        summary.new += 1
    else:
        asset_id = arow["asset_id"]

    # P0-4: in-place content change. The path may still carry a location of
    # another asset (the previous version). One path -> exactly one live
    # location: drop the stale one; if the old asset loses its last location
    # it goes status='missing' (its FTS row refreshes to path="").
    loc_any = conn.execute(
        "SELECT location_id, asset_id FROM locations WHERE path=?", (path,)
    ).fetchone()
    if loc_any is not None and loc_any["asset_id"] != asset_id:
        old_asset = loc_any["asset_id"]
        conn.execute("DELETE FROM locations WHERE location_id=?", (loc_any["location_id"],))
        left = conn.execute(
            "SELECT COUNT(*) FROM locations WHERE asset_id=?", (old_asset,)
        ).fetchone()[0]
        if left == 0:
            # N8: lifecycle carries *why* it went missing — 'superseded'
            # (edited in place; a newer asset owns the path) stays
            # distinguishable from a truly lost file; gc can collect it.
            conn.execute(
                """UPDATE assets SET status='missing',
                      lifecycle=CASE WHEN lifecycle IN ('generated','quarantined')
                                     THEN lifecycle ELSE 'superseded' END
                    WHERE asset_id=? AND status!='missing'""",
                (old_asset,),
            )
            search_mod.upsert_fts_row(conn, old_asset)
        summary.superseded += 1

    lrow = conn.execute(
        "SELECT location_id FROM locations WHERE asset_id=? AND path=?", (asset_id, path)
    ).fetchone()
    if lrow is None:
        conn.execute(
            """INSERT INTO locations(asset_id, root_id, path, inode, size, mtime_ns)
               VALUES(?,?,?,?,?,?)""",
            (asset_id, root["root_id"], path, st.st_ino, st.st_size, st.st_mtime_ns),
        )
        _recompute_primary(conn, asset_id, roots)
    else:
        conn.execute(
            """UPDATE locations SET inode=?, size=?, mtime_ns=?, note=NULL
                WHERE location_id=?""",
            (st.st_ino, st.st_size, st.st_mtime_ns, lrow["location_id"]),
        )
    # R3-1/R4-1: a file that regains a location re-qualifies its asset
    # (delete-then-restore, version rollback, import relocate). The
    # lifecycle rollback is CONDITIONAL on the old status:
    #   missing ∧ superseded  -> auto-demote by an in-place edit -> active
    #   ok ∧ superseded       -> version-supersede verdict -> PRESERVED
    # (the CASE reads the pre-update status). Unconditional rollback used to
    # erase optimize's verdict on every touch/--rehash.
    conn.execute(
        """UPDATE assets SET status='ok',
              lifecycle=CASE WHEN status='missing' AND lifecycle='superseded'
                             THEN 'active' ELSE lifecycle END,
              last_seen=?
           WHERE asset_id=?""",
        (now, asset_id),
    )
    if not is_new:
        summary.updated += 1  # P2-18: new files count once (new), not twice

    if is_new or reextract:
        # R8-2: `--rehash` sends every file to the slow path (hit requires
        # `not rehash`), which used to extract only is_new files — the flag
        # combo silently no-op'd reextract. Extract whenever asked.
        extract_mod.extract_asset(conn, asset_id, path, ext)  # writes texts.body
        if reextract:
            summary.reextracted += 1
    classify_mod.classify_asset(conn, asset_id, root_name, rel, path)
    search_mod.upsert_fts_row(conn, asset_id)

    conn.execute(
        """INSERT INTO scan_state(path, root_id, inode, size, mtime_ns, sha256, asset_id, scanned_at)
           VALUES(?,?,?,?,?,?,?,?)
           ON CONFLICT(path) DO UPDATE SET root_id=excluded.root_id, inode=excluded.inode,
             size=excluded.size, mtime_ns=excluded.mtime_ns, sha256=excluded.sha256,
             asset_id=excluded.asset_id, scanned_at=excluded.scanned_at""",
        (path, root["root_id"], st.st_ino, st.st_size, st.st_mtime_ns, sha, asset_id, now),
    )


def _scan_root(conn: sqlite3.Connection, root: dict, rehash: bool, reextract: bool,
               limit, summary: ScanSummary, progress_every: int, progress_cb,
               roots: dict[int, tuple[str, str]], unverified: set[str]) -> tuple[int | None, bool]:
    root_path = root["path"]
    root_name = root["name"]
    ignore = Ignore.from_file(os.path.join(root_path, IGNORE_NAME))
    remaining = limit
    complete = True

    def walk_error(exc):
        nonlocal complete
        complete = False

    for dirpath, dirnames, filenames in os.walk(root_path, followlinks=False, onerror=walk_error):
        if remaining is not None and remaining <= 0:
            break
        rel_dir = os.path.relpath(dirpath, root_path)
        rel_prefix = "" if rel_dir == "." else rel_dir + os.sep
        dirnames.sort()
        kept = []
        for d in dirnames:
            rel = (rel_prefix + d).replace(os.sep, "/")
            if d in SKIP_DIRS or ignore.ignored(rel, True):
                continue
            kept.append(d)
        dirnames[:] = kept
        for fn in sorted(filenames):
            if remaining is not None and remaining <= 0:
                break
            if fn in SKIP_FILES:
                continue
            rel = (rel_prefix + fn).replace(os.sep, "/")
            if ignore.ignored(rel, False):  # P1-8: file rules apply too
                continue
            abspath = os.path.join(dirpath, fn)
            try:
                st = os.stat(abspath, follow_symlinks=False)
            except OSError:
                unverified.add(abspath)
                summary.unreadable += 1
                continue
            if st.st_size == 0:
                continue  # zero-byte skip
            summary.scanned += 1
            _process_file(conn, root, root_name, rel, abspath, st, rehash, reextract,
                          summary, roots)
            if summary.scanned % COMMIT_EVERY == 0:
                conn.commit()  # P2-16: resumable mid-root
            if progress_cb and summary.scanned % progress_every == 0:
                progress_cb(dict(asdict(summary)))
            if remaining is not None:
                remaining -= 1
    conn.commit()
    return remaining, complete and (remaining is None or remaining > 0)


def _missing_pass(conn: sqlite3.Connection, root_ids: list[int], unverified: set[str]) -> int:
    checked = set(root_ids)
    gone = 0
    for root_id in root_ids:
        rows = conn.execute(
            "SELECT path, asset_id FROM scan_state WHERE root_id=?", (root_id,)
        ).fetchall()
        for r in rows:
            if r["path"] in unverified or os.path.exists(r["path"]):
                continue
            conn.execute("UPDATE locations SET note='gone' WHERE path=?", (r["path"],))
            gone += 1
            if r["asset_id"]:
                live = any(
                    ((l["root_id"] not in checked or l["path"] in unverified) and l["note"] != "gone")
                    or os.path.exists(l["path"])
                    for l in conn.execute(
                        "SELECT path, root_id, note FROM locations WHERE asset_id=?", (r["asset_id"],)
                    )
                )
                if not live:
                    conn.execute(
                        "UPDATE assets SET status='missing' WHERE asset_id=? AND status!='missing'",
                        (r["asset_id"],),
                    )
    conn.commit()
    return gone


def scan(conn: sqlite3.Connection, roots: list[str] | None = None, rehash: bool = False,
         limit: int | None = None, progress_every: int = 1000,
         progress_cb=None, reextract: bool = False) -> dict:
    """Scan registered roots (or the named ones). Returns a summary dict.
    ``reextract`` re-runs extractors on unchanged files (backfill for assets
    scanned before an extractor existed, or after fixing a drop-in)."""
    all_roots = [dict(r) for r in conn.execute("SELECT * FROM roots ORDER BY root_id")]
    if not all_roots:
        raise ValueError("no roots registered — use `ae root add <name> <path>`")
    if roots:
        by_name = {r["name"]: r for r in all_roots}
        selected = []
        for name in roots:
            if name not in by_name:
                raise ValueError(f"unknown root: {name}")
            selected.append(by_name[name])
    else:
        selected = all_roots

    summary = ScanSummary()
    roots_map = _roots_map(conn)
    remaining = limit
    checked = []
    unverified: set[str] = set()
    for root in selected:
        remaining, complete = _scan_root(conn, root, rehash, reextract, remaining, summary,
                                         progress_every, progress_cb, roots_map, unverified)
        if complete and os.path.isdir(root["path"]):
            checked.append(root["root_id"])
        if remaining is not None and remaining <= 0:
            break
    # An interrupted walk cannot establish that previously indexed paths disappeared.
    summary.missing = _missing_pass(conn, checked, unverified)
    out = asdict(summary)
    out["roots"] = [r["name"] for r in selected]
    if len(checked) != len(selected):
        out["incomplete_roots"] = [r["name"] for r in selected if r["root_id"] not in checked]
    return out