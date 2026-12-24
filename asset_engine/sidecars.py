"""Sidecar export: ``.ae/<relpath>.json`` mirrors (TagSpaces cleanMetaData analog).

Per location under a primary root, write ``<out or <root>/.ae>/<root-relative
path>.json`` — pretty-printed, allowlisted keys (asset_id, sha256, path,
tags grouped by namespace, rating, lifecycle, status, relations, work,
rights, note). Export is a mirror; the DB is source of truth. No import path
(agents write tags via CLI/MCP). Zero-byte/missing/gone locations skipped.

Conservative options (P2-17): ``dry_run`` counts without writing;
``only_tagged`` skips assets carrying no tags; ``skip_kinds`` drops whole
kinds (e.g. code/font sidecars with no metadata value).

The inverse direction (COMPARISON 3.3): ``import_sidecars`` reads the
mirrors back — an external tool may edit ``.ae/*.json`` (tags/rating/
rights) and ``ae import-sidecars`` folds the edits into the DB as manual
tags / rating / rights. Scope is deliberately narrow: relations, work
membership and lifecycle stay engine-written.
"""

from __future__ import annotations

import json
import os
import sqlite3


def _primary_path(conn, asset_id: int) -> str:
    r = conn.execute(
        "SELECT path FROM locations WHERE asset_id=? AND is_primary=1", (asset_id,)
    ).fetchone()
    if r is None:
        r = conn.execute(
            "SELECT path FROM locations WHERE asset_id=? ORDER BY location_id LIMIT 1",
            (asset_id,),
        ).fetchone()
    return r["path"] if r else ""


def _sidecar_for(conn, asset_id: int, path: str, note: str | None) -> dict:
    a = conn.execute(
        "SELECT sha256, rating, lifecycle, status FROM assets WHERE asset_id=?",
        (asset_id,),
    ).fetchone()
    data: dict = {
        "asset_id": asset_id,
        "sha256": a["sha256"],
        "path": path,
        "tags": {},
        "rating": a["rating"],
        "lifecycle": a["lifecycle"],
        "status": a["status"],
        "relations": [],
    }
    for t in conn.execute(
        """SELECT t.name, t.namespace FROM asset_tags at JOIN tags t ON t.tag_id=at.tag_id
            WHERE at.asset_id=? ORDER BY t.namespace, t.name""",
        (asset_id,),
    ):
        ns = t["namespace"]
        local = t["name"]
        if ns != "tag" and local.startswith(ns + ":"):
            local = local[len(ns) + 1:]
        data["tags"].setdefault(ns, []).append(local)
    for r in conn.execute(
        "SELECT type, dst_id AS other_id FROM relations WHERE src_id=?", (asset_id,)
    ):
        data["relations"].append(
            {"type": r["type"], "target_path": _primary_path(conn, r["other_id"]),
             "direction": "out"}
        )
    for r in conn.execute(
        "SELECT type, src_id AS other_id FROM relations WHERE dst_id=?", (asset_id,)
    ):
        data["relations"].append(
            {"type": r["type"], "target_path": _primary_path(conn, r["other_id"]),
             "direction": "in"}
        )
    w = conn.execute(
        """SELECT w.title, wp.role FROM work_parts wp JOIN works w ON w.work_id=wp.work_id
            WHERE wp.asset_id=? AND w.status='active' ORDER BY wp.rowid LIMIT 1""",
        (asset_id,),
    ).fetchone()
    if w:
        data["work"] = {"title": w["title"], "role": w["role"]}
    rights = conn.execute(
        "SELECT license, credit, attribution_required, publishable FROM rights WHERE asset_id=?",
        (asset_id,),
    ).fetchone()
    if rights:
        data["rights"] = {
            "license": rights["license"],
            "credit": rights["credit"],
            "attribution_required": bool(rights["attribution_required"]),
            "publishable": bool(rights["publishable"]),
        }
    if note:
        data["note"] = note
    return data


def import_sidecars(conn: sqlite3.Connection, root: str | None = None,
                    out: str | None = None, dry_run: bool = False) -> dict:
    """Read ``.ae/*.json`` mirrors back into the DB (tags → manual, rating,
    rights license/credit). Asset resolved by asset_id, falling back to the
    sidecar's location path."""
    from . import db as dbmod
    from . import search as search_mod

    roots = [dict(r) for r in conn.execute("SELECT * FROM roots ORDER BY root_id")]
    if root:
        roots = [r for r in roots if r["name"] == root]
        if not roots:
            raise ValueError(f"unknown root: {root}")
    scanned = applied = skipped = tags_n = 0
    touched: set[int] = set()
    for rt in roots:
        base = out or os.path.join(rt["path"], ".ae")
        if not os.path.isdir(base):
            continue
        for dirpath, _dirs, files in os.walk(base):
            for fn in sorted(files):
                if not fn.endswith(".json"):
                    continue
                p = os.path.join(dirpath, fn)
                scanned += 1
                try:
                    with open(p, encoding="utf-8") as f:
                        data = json.load(f)
                except (ValueError, OSError):
                    skipped += 1
                    continue
                aid = data.get("asset_id")
                if aid is None or conn.execute(
                    "SELECT 1 FROM assets WHERE asset_id=?", (aid,)
                ).fetchone() is None:
                    pth = data.get("path")
                    r = conn.execute(
                        "SELECT asset_id FROM locations WHERE path=? LIMIT 1", (pth,)
                    ).fetchone() if pth else None
                    aid = r["asset_id"] if r else None
                if aid is None:
                    skipped += 1
                    continue
                if not dry_run:
                    for ns, names in (data.get("tags") or {}).items():
                        for name in names:
                            display = name if ns in ("", "tag") else f"{ns}:{name}"
                            dbmod.add_tag(conn, aid, display, source="manual")
                            tags_n += 1
                    rating = data.get("rating")
                    if rating:
                        dbmod.set_rating(conn, aid, float(rating))
                    rights = data.get("rights") or {}
                    lic, cred = rights.get("license"), rights.get("credit")
                    if lic or cred:
                        conn.execute(
                            """INSERT INTO rights(asset_id, license, credit) VALUES(?,?,?)
                               ON CONFLICT(asset_id) DO UPDATE SET
                                 license=COALESCE(excluded.license, license),
                                 credit=COALESCE(excluded.credit, credit)""",
                            (aid, lic, cred),
                        )
                    touched.add(aid)
                applied += 1
    if not dry_run and touched:
        search_mod.refresh_fts(conn, touched)
        conn.commit()
    return {"scanned": scanned, "applied": applied, "skipped": skipped,
            "tags": tags_n, "dry_run": dry_run}


def export_sidecars(conn: sqlite3.Connection, root: str | None = None,
                    out: str | None = None, dry_run: bool = False,
                    only_tagged: bool = False, skip_kinds: tuple | str = ()) -> dict:
    roots = [dict(r) for r in conn.execute("SELECT * FROM roots ORDER BY root_id")]
    if root:
        roots = [r for r in roots if r["name"] == root]
        if not roots:
            raise ValueError(f"unknown root: {root}")
    if isinstance(skip_kinds, str):
        skip_kinds = (skip_kinds,)
    skip_kinds = {k for k in skip_kinds if k}
    written = skipped = 0
    per_root: dict = {}
    for rt in roots:
        base = out or os.path.join(rt["path"], ".ae")
        n = 0
        for loc in conn.execute(
            """SELECT l.path, l.note, a.asset_id, a.kind,
                      EXISTS (SELECT 1 FROM asset_tags at3
                               WHERE at3.asset_id=a.asset_id) AS has_tags
                 FROM locations l JOIN assets a ON a.asset_id=l.asset_id
                WHERE l.root_id=?""",
            (rt["root_id"],),
        ):
            path = loc["path"]
            try:
                st = os.stat(path)
            except OSError:
                skipped += 1
                continue
            if st.st_size == 0 or loc["note"] == "gone":
                skipped += 1
                continue
            if only_tagged and not loc["has_tags"]:
                skipped += 1
                continue
            if loc["kind"] in skip_kinds:
                skipped += 1
                continue
            rel = os.path.relpath(path, rt["path"]).replace(os.sep, "/")
            if rel.startswith(".."):
                skipped += 1
                continue
            dest = os.path.join(base, rel + ".json")
            if not dry_run:
                data = _sidecar_for(conn, loc["asset_id"], path, loc["note"])
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                    f.write("\n")
            n += 1
            written += 1
        per_root[rt["name"]] = {"written": n, "base": base}
    return {"roots": per_root, "written": written, "skipped": skipped,
            "dry_run": dry_run}