"""Adoption: manifest.jsonl + list-scan snapshots; works model + parts.

``adopt_manifest`` matches rows by sha256 (primary) else by
path/archive_path/source_path against locations; sets facets (manifest wins —
classify NULL-fills), width/height, rights, provenance, and tags
(row ``tags`` -> ``tag:`` ns, ``styles`` -> ``style:`` ns, source='manifest').
Idempotent.

``adopt_listscan`` parses ``.list-scan-*.json``: book_dirs entries -> works
(kind='book', dir=abs path, meta from the scan); ``top_level_sources`` ->
works with dir=NULL, one role='source' part per loose ebook. ``work_parts``
are filled by book-dir conventions (rules.role_for_path).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3

from . import db as dbmod
from . import rules
from .db import now_iso

_CHAPTER_NUM_RE = re.compile(r"^(\d+)")


# ------------------------------------------------------------------ manifest adoption

def adopt_manifest(conn: sqlite3.Connection, path: str) -> dict:
    roots = [dict(r) for r in conn.execute("SELECT root_id, name, path FROM roots")]
    rows = matched = unmatched = bad_lines = 0
    unmatched_samples: list = []
    bad_samples: list = []
    touched: set[int] = set()

    def resolve_path(p: str):
        r = conn.execute("SELECT asset_id FROM locations WHERE path=? LIMIT 1", (p,)).fetchone()
        if r:
            return r["asset_id"]
        for root in roots:
            cand = os.path.join(root["path"], p.replace(os.altsep, os.sep) if os.altsep else p)
            r = conn.execute(
                "SELECT asset_id FROM locations WHERE path=? LIMIT 1", (cand,)
            ).fetchone()
            if r:
                return r["asset_id"]
        return None

    with open(path, encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                bad_lines += 1  # P2-20: one bad line must not kill the batch
                if len(bad_samples) < 5:
                    bad_samples.append(lineno)
                continue
            if not isinstance(row, dict):
                # R11-1: a bare string/list line used to crash the batch
                # (AttributeError on .get)
                bad_lines += 1
                if len(bad_samples) < 5:
                    bad_samples.append(lineno)
                continue
            rows += 1
            asset_id = None
            sha = row.get("sha256")
            if sha:
                r = conn.execute(
                    "SELECT asset_id FROM assets WHERE sha256=?", (sha,)
                ).fetchone()
                if r:
                    asset_id = r["asset_id"]
            if asset_id is None:
                for key in ("path", "archive_path", "source_path"):
                    p = row.get(key)
                    if p:
                        asset_id = resolve_path(p)
                        if asset_id:
                            break
            if asset_id is None:
                # R11-2: manifests that carry no sha/path the roots can
                # resolve — try source_asset_id / id against the manifest_id
                # the assets_lib manifest adoption recorded in meta
                for key in ("source_asset_id", "id"):
                    mid = row.get(key)
                    if mid is not None:
                        r = conn.execute(
                            "SELECT asset_id FROM assets "
                            "WHERE json_extract(meta,'$.manifest_id')=? LIMIT 1",
                            (str(mid),),
                        ).fetchone()
                        if r:
                            asset_id = r["asset_id"]
                            break
            if asset_id is None:
                unmatched += 1
                if len(unmatched_samples) < 20:
                    unmatched_samples.append(row.get("path") or row.get("id"))
                continue
            matched += 1
            _adopt_row(conn, asset_id, row)
            touched.add(asset_id)
    conn.commit()
    if touched:
        from . import search as search_mod

        search_mod.refresh_fts(conn, touched)  # P0-6
        # R15-1: refresh runs AFTER the commit above, so the FTS writes
        # need their own commit — without it the CLI's connection close
        # rolled them back and the index drifted from asset_tags/texts.
        conn.commit()
    result = {
        "rows": rows,
        "matched": matched,
        "unmatched": unmatched,
        "bad_lines": bad_lines,
        "bad_line_numbers": bad_samples,
        "unmatched_samples": unmatched_samples,
    }
    return result


def works_add(conn: sqlite3.Connection, title: str, kind: str = "project",
              dirpath: str | None = None, root_id: int | None = None,
              meta: dict | None = None) -> int:
    """Create (or find) a work by title+kind — the manual entry point for
    project works (idempotent; adopt_listscan uses _upsert_work by dir)."""
    r = conn.execute(
        "SELECT work_id FROM works WHERE title=? AND kind=? AND status='active'",
        (title, kind),
    ).fetchone()
    if r:
        return r["work_id"]
    cur = conn.execute(
        "INSERT INTO works(title, kind, dir, root_id, meta) VALUES(?,?,?,?,?)",
        (title, kind, dirpath, root_id,
         json.dumps(meta or {}, ensure_ascii=False)),
    )
    return cur.lastrowid


def _adopt_row(conn: sqlite3.Connection, asset_id: int, row: dict) -> None:
    # COALESCE everywhere (R11-2 follow-up): a SPARSE manifest (description
    # layer only, no facet fields) must not NULL out the facets a fuller
    # manifest/classify had set — manifest wins where present, existing
    # value survives where the row is silent. (A real description-only
    # manifest matched 32 photos and wiped their kind/category before this.)
    conn.execute(
        """UPDATE assets SET category=COALESCE(?, category),
                kind=COALESCE(?, kind), subtype=COALESCE(?, subtype),
                topic=COALESCE(?, topic), project=COALESCE(?, project),
                width=COALESCE(?, width), height=COALESCE(?, height)
           WHERE asset_id=?""",
        (
            row.get("category"), row.get("kind"), row.get("subtype"),
            row.get("topic"), row.get("project"),
            row.get("width"), row.get("height"), asset_id,
        ),
    )
    attrib = 1 if row.get("attribution_required") else 0
    publishable = 1 if row.get("publishable", True) else 0
    conn.execute(
        """INSERT INTO rights(asset_id, license, credit, attribution_required, publishable)
           VALUES(?,?,?,?,?)
           ON CONFLICT(asset_id) DO UPDATE SET license=excluded.license,
             credit=excluded.credit, attribution_required=excluded.attribution_required,
             publishable=excluded.publishable""",
        (asset_id, row.get("license"), row.get("credit"), attrib, publishable),
    )
    sp = row.get("source_path") or None
    exists = conn.execute(
        """SELECT 1 FROM provenance WHERE asset_id=? AND harvested_by='manifest'
             AND source_path IS ?""",
        (asset_id, sp),
    ).fetchone()
    if not exists:
        conn.execute(
            """INSERT INTO provenance(asset_id, source_path, source_root, harvested_by, harvested_at)
               VALUES(?,?,?,?,?)""",
            (asset_id, sp, "manifest", "manifest", now_iso()),
        )
    arow = conn.execute("SELECT meta FROM assets WHERE asset_id=?", (asset_id,)).fetchone()
    try:
        meta = json.loads(arow["meta"]) if arow and arow["meta"] else {}
    except (ValueError, TypeError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    if row.get("id"):
        meta["manifest_id"] = row["id"]
    # R12-4/D6: the description layer — title/description/suggested_use
    # become searchable text. Written to texts.body only when the body is
    # empty (never clobbers extracted text); always recorded in
    # meta.manifest_desc. refresh_fts runs after the batch (touched set).
    desc = "\n".join(str(row[k]) for k in ("title", "description", "suggested_use")
                     if row.get(k))
    if desc:
        meta["manifest_desc"] = desc
        t = conn.execute("SELECT body FROM texts WHERE asset_id=?", (asset_id,)).fetchone()
        if not t or not (t["body"] or "").strip():
            from . import extract as extract_mod
            extract_mod.write_body(conn, asset_id, desc)
    conn.execute(
        "UPDATE assets SET meta=? WHERE asset_id=?",
        (json.dumps(meta, ensure_ascii=False), asset_id),
    )
    for t in row.get("tags") or []:
        dbmod.add_tag(conn, asset_id, t, source="manifest")
    for s in row.get("styles") or []:
        dbmod.add_tag(conn, asset_id, s, source="manifest", namespace="style")


# ------------------------------------------------------------------ list-scan adoption

def adopt_listscan(conn: sqlite3.Connection, path: str,
                   root: str | None = None) -> dict:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    scan_date = data.get("scan_date")
    if root:
        root_row = conn.execute(
            "SELECT * FROM roots WHERE name=? ORDER BY root_id LIMIT 1", (root,)
        ).fetchone()
        if root_row is None:
            raise ValueError(f"unknown root: {root!r} (ae root list)")
    else:
        root_row = conn.execute("SELECT * FROM roots ORDER BY root_id LIMIT 1").fetchone()
    root_id = root_row["root_id"] if root_row else None
    works_created = parts_filled = loose = 0

    for entry in data.get("book_dirs", []):
        d = entry.get("dir")
        if not d or d == ".":
            continue
        d = os.path.normpath(d)  # list-scan dirs carry a "./" prefix
        if d == ".":
            continue
        title = os.path.basename(d.rstrip("/"))
        dir_abs = os.path.join(root_row["path"], d) if root_row else d
        meta = json.dumps(
            {
                "md_count": entry.get("md_count"),
                "md_latest": entry.get("md_latest"),
                "zh_count": entry.get("zh_count"),
                "zh_latest": entry.get("zh_latest"),
                "scan_date": scan_date,
                "child_dirs": entry.get("child_dirs"),
            },
            ensure_ascii=False,
        )
        work_id = _upsert_work(conn, title, "book", dir_abs, root_id, meta)
        works_created += 1
        if root_row:
            parts_filled += fill_parts_by_convention(conn, work_id, root_id, d)

    # Contingency: the list-scan's book_dirs misses some
    # top-level dirs (figure-only / no-ebook dirs), so enumerate the root and
    # create works for uncovered top-level dirs — numbered -> book, else topic.
    if root_row:
        covered = {
            wr["dir"]
            for wr in conn.execute("SELECT dir FROM works WHERE dir IS NOT NULL")
        }
        try:
            entries = sorted(os.scandir(root_row["path"]), key=lambda e: e.name)
        except OSError:
            entries = []
        for ent in entries:
            if ent.name.startswith(".") or not ent.is_dir(follow_symlinks=True):
                continue
            if ent.path in covered:
                continue
            kind = "book" if re.match(r"^\d+$", ent.name) else "topic"
            meta = json.dumps(
                {"scan_date": scan_date, "supplemental": True}, ensure_ascii=False
            )
            work_id = _upsert_work(conn, ent.name, kind, ent.path, root_id, meta)
            works_created += 1
            parts_filled += fill_parts_by_convention(conn, work_id, root_id, ent.name)

    for name in data.get("top_level_sources", []):
        asset_id = _find_asset_by_name(conn, root_id, name) if root_id else None
        if asset_id is None:
            continue
        title = os.path.splitext(name)[0]
        meta = json.dumps({"scan_date": scan_date, "loose": True}, ensure_ascii=False)
        work_id = _upsert_work(conn, title, "book", None, root_id, meta)
        works_created += 1
        position = None
        m = _CHAPTER_NUM_RE.match(os.path.splitext(name)[0])
        if m:
            position = int(m.group(1))
        work_part_add(conn, work_id, asset_id, "source", position=position)
        loose += 1
    conn.commit()
    return {
        "works": works_created,
        "parts_filled": parts_filled,
        "loose_ebooks": loose,
        "scan_date": scan_date,
    }


def _upsert_work(conn, title, kind, dir_abs, root_id, meta) -> int:
    if dir_abs:
        r = conn.execute("SELECT work_id FROM works WHERE dir=?", (dir_abs,)).fetchone()
    else:
        r = conn.execute(
            "SELECT work_id FROM works WHERE dir IS NULL AND title=?", (title,)
        ).fetchone()
    if r:
        conn.execute(
            "UPDATE works SET title=?, kind=?, root_id=COALESCE(?, root_id), meta=? WHERE work_id=?",
            (title, kind, root_id, meta, r["work_id"]),
        )
        return r["work_id"]
    cur = conn.execute(
        "INSERT INTO works(title, kind, dir, root_id, meta) VALUES(?,?,?,?,?)",
        (title, kind, dir_abs, root_id, meta),
    )
    return cur.lastrowid


def _find_asset_by_name(conn, root_id: int, name: str):
    for r in conn.execute(
        "SELECT asset_id, path FROM locations WHERE root_id=?", (root_id,)
    ):
        if os.path.basename(r["path"]) == name:
            return r["asset_id"]
    return None


def fill_parts_by_convention(conn, work_id: int, root_id: int, rel_dir: str) -> int:
    """Attach every asset with a location under the work dir with a conventional role."""
    root = conn.execute("SELECT * FROM roots WHERE root_id=?", (root_id,)).fetchone()
    if root is None:
        return 0
    prefix = (
        os.path.join(root["path"], rel_dir) + os.sep
        if rel_dir not in ("", ".")
        else root["path"] + os.sep
    )
    n = 0
    for r in conn.execute(
        "SELECT asset_id, path FROM locations WHERE root_id=?", (root_id,)
    ):
        path = r["path"]
        if not path.startswith(prefix):
            continue
        rel = os.path.relpath(path, prefix.rstrip(os.sep)).replace(os.sep, "/")
        role = rules.role_for_path(rel)
        position = None
        m = _CHAPTER_NUM_RE.match(os.path.basename(rel))
        if m:
            position = int(m.group(1))
        work_part_add(conn, work_id, r["asset_id"], role, position=position)
        n += 1
    return n


# ------------------------------------------------------------------ works CRUD

def work_part_add(conn, work_id: int, asset_id: int, role: str, position=None,
                  note=None) -> None:
    conn.execute(
        """INSERT INTO work_parts(work_id, asset_id, role, position, note) VALUES(?,?,?,?,?)
           ON CONFLICT(work_id, asset_id, role) DO UPDATE SET
             position=COALESCE(excluded.position, position),
             note=COALESCE(excluded.note, note)""",
        (work_id, asset_id, role, position, note),
    )


def works_list(conn, kind: str | None = None) -> list[dict]:
    sql = "SELECT * FROM works"
    params: list = []
    if kind:
        sql += " WHERE kind=?"
        params.append(kind)
    sql += " ORDER BY work_id"
    out = []
    for r in conn.execute(sql, params):
        w = dict(r)
        w["parts"] = [
            dict(p)
            for p in conn.execute(
                """SELECT wp.asset_id, wp.role, wp.position, a.sha256,
                          COALESCE((SELECT l.path FROM locations l WHERE l.asset_id=wp.asset_id AND l.is_primary=1 LIMIT 1), '') AS path
                     FROM work_parts wp JOIN assets a ON a.asset_id=wp.asset_id
                    WHERE wp.work_id=? ORDER BY wp.role, wp.position""",
                (w["work_id"],),
            )
        ]
        out.append(w)
    return out


def works_show(conn, work_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM works WHERE work_id=?", (work_id,)).fetchone()
    if r is None:
        return None
    w = dict(r)
    w["parts"] = [
        dict(p)
        for p in conn.execute(
            """SELECT wp.asset_id, wp.role, wp.position, wp.note, a.sha256,
                      COALESCE((SELECT l.path FROM locations l WHERE l.asset_id=wp.asset_id AND l.is_primary=1 LIMIT 1), '') AS path
                 FROM work_parts wp JOIN assets a ON a.asset_id=wp.asset_id
                WHERE wp.work_id=? ORDER BY wp.role, wp.position""",
            (work_id,),
        )
    ]
    return w


def _work_rep(conn, work_id: int):
    r = conn.execute(
        "SELECT asset_id FROM work_parts WHERE work_id=? AND role='source' ORDER BY rowid LIMIT 1",
        (work_id,),
    ).fetchone()
    if r:
        return r["asset_id"]
    r = conn.execute(
        "SELECT asset_id FROM work_parts WHERE work_id=? ORDER BY rowid LIMIT 1", (work_id,)
    ).fetchone()
    return r["asset_id"] if r else None


def works_merge(conn, keep_id: int, into_id: int) -> dict:
    """Move parts of ``into_id`` into ``keep_id``; re-point part-of relations at
    keep's representative asset; retire ``into_id``."""
    if keep_id == into_id:
        raise ValueError(f"cannot merge work {keep_id} into itself")
    moved_parts = moved_rels = 0
    for p in conn.execute(
        "SELECT asset_id, role, position, note FROM work_parts WHERE work_id=?", (into_id,)
    ).fetchall():
        dup = conn.execute(
            "SELECT 1 FROM work_parts WHERE work_id=? AND asset_id=? AND role=?",
            (keep_id, p["asset_id"], p["role"]),
        ).fetchone()
        if dup:
            continue
        conn.execute(
            "INSERT INTO work_parts(work_id, asset_id, role, position, note) VALUES(?,?,?,?,?)",
            (keep_id, p["asset_id"], p["role"], p["position"], p["note"]),
        )
        moved_parts += 1
    conn.execute("DELETE FROM work_parts WHERE work_id=?", (into_id,))

    rep_into = _work_rep(conn, into_id)
    rep_keep = _work_rep(conn, keep_id)
    if rep_into and rep_keep and rep_into != rep_keep:
        for r in conn.execute(
            "SELECT relation_id, src_id FROM relations WHERE dst_id=? AND type='part-of'",
            (rep_into,),
        ).fetchall():
            dup = conn.execute(
                "SELECT 1 FROM relations WHERE src_id=? AND dst_id=? AND type='part-of'",
                (r["src_id"], rep_keep, "part-of"),
            ).fetchone()
            if dup:
                conn.execute("DELETE FROM relations WHERE relation_id=?", (r["relation_id"],))
            else:
                conn.execute(
                    "UPDATE relations SET dst_id=? WHERE relation_id=?", (rep_keep, r["relation_id"])
                )
            moved_rels += 1

    conn.execute(
        "UPDATE works SET status='retired', meta=? WHERE work_id=?",
        (json.dumps({"merged_into": keep_id}), into_id),
    )
    conn.commit()
    return {
        "kept": keep_id,
        "merged": into_id,
        "parts_moved": moved_parts,
        "relations_moved": moved_rels,
    }


# ------------------------------------------------------------------ collections CRUD

def collections_list(conn) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM collections ORDER BY collection_id"):
        c = dict(r)
        c["assets"] = [
            dict(a)
            for a in conn.execute(
                """SELECT ca.asset_id, ca.position, ca.note, a.sha256,
                          COALESCE((SELECT l.path FROM locations l WHERE l.asset_id=ca.asset_id AND l.is_primary=1 LIMIT 1), '') AS path
                     FROM collection_assets ca JOIN assets a ON a.asset_id=ca.asset_id
                    WHERE ca.collection_id=? ORDER BY ca.position, ca.asset_id""",
                (c["collection_id"],),
            )
        ]
        out.append(c)
    return out


def collection_add(conn, name: str, kind: str = "manual", parent_id=None,
                   description=None) -> int:
    cur = conn.execute(
        "INSERT INTO collections(name, parent_id, kind, description) VALUES(?,?,?,?)",
        (name, parent_id, kind, description),
    )
    conn.commit()
    return cur.lastrowid


def collection_remove(conn, collection_id: int) -> bool:
    cur = conn.execute("DELETE FROM collections WHERE collection_id=?", (collection_id,))
    conn.commit()
    return cur.rowcount > 0


def collection_asset_add(conn, collection_id: int, asset_id: int, position=None,
                         note=None) -> None:
    conn.execute(
        """INSERT INTO collection_assets(collection_id, asset_id, position, note) VALUES(?,?,?,?)
           ON CONFLICT(collection_id, asset_id) DO UPDATE SET
             position=COALESCE(excluded.position, position), note=COALESCE(excluded.note, note)""",
        (collection_id, asset_id, position, note),
    )
    conn.commit()


def collection_asset_rm(conn, collection_id: int, asset_id: int) -> bool:
    cur = conn.execute(
        "DELETE FROM collection_assets WHERE collection_id=? AND asset_id=?",
        (collection_id, asset_id),
    )
    conn.commit()
    return cur.rowcount > 0