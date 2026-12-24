"""``ae export`` — CSV/JSONL/BibTeX interchange (COMPARISON 3.3).

Pure-text adapters over one row query: the DB stays the source of truth,
exports are read-only snapshots for spreadsheets, other pipelines and
academic tooling. BibTeX emits one ``@book`` per active book work (title,
keywords from the source part's tags, note = the source part's primary
path). Zero new dependencies.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3

COLS = ("asset_id", "sha256", "ext", "kind", "category", "subtype", "topic",
        "project", "status", "lifecycle", "rating", "bytes", "width",
        "height", "duration_ms", "path", "tags", "work", "license", "credit")


def export_rows(conn: sqlite3.Connection, root: str | None = None,
                limit: int | None = None) -> list[dict]:
    root_id = None
    if root:
        r = conn.execute("SELECT root_id FROM roots WHERE name=?", (root,)).fetchone()
        if r is None:
            raise ValueError(f"unknown root: {root!r} (ae root list)")
        root_id = r["root_id"]
    sql = f"""
        SELECT a.asset_id, a.sha256, a.ext, a.kind, a.category, a.subtype,
               a.topic, a.project, a.status, a.lifecycle, a.rating, a.bytes,
               a.width, a.height, a.duration_ms,
               (SELECT l.path FROM locations l WHERE l.asset_id=a.asset_id
                 ORDER BY l.is_primary DESC, l.location_id LIMIT 1) AS path,
               (SELECT group_concat(
                         CASE WHEN t.namespace = 'tag' THEN t.name
                              ELSE t.namespace || ':' || t.name END, ',')
                  FROM asset_tags at JOIN tags t ON t.tag_id=at.tag_id
                  WHERE at.asset_id=a.asset_id) AS tags,
               (SELECT w2.title FROM work_parts wp
                  JOIN works w2 ON w2.work_id=wp.work_id
                  WHERE wp.asset_id=a.asset_id ORDER BY wp.work_id LIMIT 1) AS work,
               rt.license, rt.credit
          FROM assets a
          LEFT JOIN rights rt ON rt.asset_id=a.asset_id
         WHERE 1=1
           {"AND EXISTS (SELECT 1 FROM locations lx WHERE lx.asset_id=a.asset_id AND lx.root_id=?)" if root_id else ""}
         ORDER BY a.asset_id
         {"LIMIT ?" if limit else ""}"""
    params: list = []
    if root_id is not None:
        params.append(root_id)
    if limit:
        params.append(limit)
    return [dict(r) for r in conn.execute(sql, params)]


def format_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(COLS), extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in COLS})
    return buf.getvalue()


def format_jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps({k: r.get(k) for k in COLS}, ensure_ascii=False) + "\n"
                   for r in rows)


def _bibtex_escape(s: str) -> str:
    return s.replace("{", "\\{").replace("}", "\\}")


def format_bibtex(conn: sqlite3.Connection) -> str:
    out: list[str] = []
    for w in conn.execute(
        """SELECT work_id, title FROM works
            WHERE kind='book' AND status='active' ORDER BY work_id"""
    ):
        parts = conn.execute(
            """SELECT wp.role, wp.asset_id FROM work_parts wp
                WHERE wp.work_id=? ORDER BY (wp.role='source') DESC, wp.position,
                  wp.asset_id""",
            (w["work_id"],),
        ).fetchall()
        if not parts:
            continue
        src_id = parts[0]["asset_id"]
        path = conn.execute(
            """SELECT path FROM locations WHERE asset_id=?
                ORDER BY is_primary DESC, location_id LIMIT 1""", (src_id,),
        ).fetchone()
        tags = conn.execute(
            """SELECT group_concat(CASE WHEN t.namespace='tag' THEN t.name
                                   ELSE t.namespace || ':' || t.name END, ', ')
                 FROM asset_tags at JOIN tags t ON t.tag_id=at.tag_id
                WHERE at.asset_id=?""", (src_id,),
        ).fetchone()[0] or ""
        key = re.sub(r"[^a-z0-9]", "", w["title"].lower())[:40] or f"book{w['work_id']}"
        note = _bibtex_escape(path["path"]) if path else ""
        out.append(
            f"@book{{{key},\n"
            f"  title = {{{_bibtex_escape(w['title'])}}},\n"
            + (f"  keywords = {{{_bibtex_escape(tags)}}},\n" if tags else "")
            + (f"  note = {{{note}}}\n" if note else "")
            + "}"
        )
    return "\n\n".join(out) + ("\n" if out else "")