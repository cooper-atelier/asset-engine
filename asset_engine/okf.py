"""OKF (Open Knowledge Format) description-layer exchange (appendix G.4).

The DB stays the source of truth — OKF is a mirror shape: one Markdown file
per asset with YAML-ish frontmatter (``type: Asset``, title, description,
tags, resource, sources[], status) + an ``index.md`` navigation page built
from facet counts. Zero dependencies: the frontmatter is a two-key-per-line
subset (scalars + flow lists), parsed and emitted by hand — no pyyaml.

  ``ae export-okf [--root R] [--only-tagged] [--out DIR]``  → mirror out
  ``ae adopt-okf <DIR>``                                     → read back

Adopt is idempotent: description → ``texts.body`` only when the body is
empty (never clobbers extracted text), tags → manual tags, and the file's
sha256 is recorded in ``meta.okf`` so a re-adopt of an unchanged file is a
no-op.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3

from . import db as dbmod
from . import extract as extract_mod
from .db import now_iso

_KIND_RE = re.compile(r"^([A-Za-z0-9_\-]+)\s*:\s*(.*)$")


def _slug(s: str) -> str:
    s = re.sub(r"[^\w\-]+", "-", s.strip().lower())
    return re.sub(r"^-+|-+$", "", s) or "asset"


def _yaml_scalar(v: str) -> str:
    v = v.strip()
    if v and (v[0] in "\"'[{#" or ": " in v or v.endswith(":")):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return v


def _flow_list(v: str) -> list[str]:
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        v = v[1:-1].strip()
        return [x.strip().strip("\"'") for x in v.split(",") if x.strip()]
    return [v] if v else []


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Minimal OKF frontmatter reader (scalars + flow lists only)."""
    meta: dict = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].splitlines():
                m = _KIND_RE.match(line.strip())
                if m:
                    meta[m.group(1)] = m.group(2).strip()
            body = text[end + 4:].lstrip("\n")
    return meta, body


def export_okf(conn: sqlite3.Connection, root: str | None = None,
               only_tagged: bool = False, out: str | None = None) -> dict:
    out = os.path.abspath(os.path.expanduser(out or "okf-bundle"))
    os.makedirs(out, exist_ok=True)
    where = []
    params: list = []
    if root:
        where.append("EXISTS (SELECT 1 FROM locations l JOIN roots r "
                     "ON r.root_id=l.root_id WHERE l.asset_id=a.asset_id AND r.name=?)")
        params.append(root)
    if only_tagged:
        where.append("EXISTS (SELECT 1 FROM asset_tags at WHERE at.asset_id=a.asset_id)")
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    rows = conn.execute(
        f"""SELECT a.asset_id, a.sha256, a.kind, a.category, a.subtype,
                   a.topic, a.project, a.lifecycle, a.status,
                   (SELECT l.path FROM locations l WHERE l.asset_id=a.asset_id
                     AND l.is_primary=1 LIMIT 1) AS path,
                   (SELECT l.path FROM locations l WHERE l.asset_id=a.asset_id
                     ORDER BY l.location_id LIMIT 1) AS any_path,
                   (SELECT t.body FROM texts t WHERE t.asset_id=a.asset_id) AS body,
                   (SELECT r.license FROM rights r WHERE r.asset_id=a.asset_id) AS license,
                   (SELECT r.credit FROM rights r WHERE r.asset_id=a.asset_id) AS credit
              FROM assets a{wsql} ORDER BY a.asset_id""",
        params,
    ).fetchall()
    written = 0
    for r in rows:
        aid = r["asset_id"]
        path = r["path"] or r["any_path"] or ""
        tags = [t["name"] for t in conn.execute(
            """SELECT t.name FROM asset_tags at JOIN tags t ON t.tag_id=at.tag_id
                WHERE at.asset_id=? ORDER BY t.namespace, t.name""", (aid,))]
        desc = (r["body"] or "").strip().replace("\n", " ")
        if len(desc) > 300:
            desc = desc[:300] + "…"
        title = os.path.basename(path) or f"asset-{aid}"
        lines = ["---", "type: Asset", f"title: {_yaml_scalar(title)}",
                 f"description: {_yaml_scalar(desc)}",
                 f"tags: [{', '.join(_yaml_scalar(t) for t in tags)}]",
                 f"resource: {_yaml_scalar(path)}",
                 f"kind: {r['kind'] or ''}", f"category: {r['category'] or ''}"]
        if r["subtype"]:
            lines.append(f"subtype: {r['subtype']}")
        if r["topic"]:
            lines.append(f"topic: {r['topic']}")
        if r["project"]:
            lines.append(f"project: {_yaml_scalar(r['project'])}")
        if r["license"] or r["credit"]:
            lines.append("sources:")
            lines.append(f"  - resource: {_yaml_scalar(path)}")
            if r["license"]:
                lines.append(f"    license: {_yaml_scalar(r['license'])}")
            if r["credit"]:
                lines.append(f"    credit: {_yaml_scalar(r['credit'])}")
        status = {"active": "stable", "superseded": "deprecated"}.get(
            r["lifecycle"] or "active", r["lifecycle"] or "stable")
        if r["status"] == "missing":
            status = "deprecated"
        lines.append(f"status: {status}")
        lines += ["---", ""]
        fname = f"{aid:06d}-{_slug(title)[:60]}.md"
        with open(os.path.join(out, fname), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        written += 1
    # index.md — the library-guide navigation page (facet counts)
    idx = ["---", "type: Index", "title: Asset library guide",
           f"assets: {written}", f"exported_at: {now_iso()}", "---", "",
           "# Asset library", ""]
    for field in ("category", "kind", "topic", "project"):
        frows = conn.execute(
            f"""SELECT {field} AS v, COUNT(*) AS n FROM assets
                 WHERE {field} IS NOT NULL AND {field} != ''
                 GROUP BY {field} ORDER BY n DESC LIMIT 25""").fetchall()
        if frows:
            idx.append(f"## {field}")
            idx.append("")
            idx += [f"- {r['v']} ({r['n']})" for r in frows]
            idx.append("")
    with open(os.path.join(out, "index.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(idx) + "\n")
    return {"out": out, "written": written, "index": os.path.join(out, "index.md")}


def adopt_okf(conn: sqlite3.Connection, bundle: str) -> dict:
    """Read a bundle back: description → texts.body (only when empty),
    tags → manual tags. Idempotent via meta.okf sha256 per file."""
    bundle = os.path.abspath(os.path.expanduser(bundle))
    read = skipped = tagged = 0
    touched: list[int] = []
    for fname in sorted(os.listdir(bundle)):
        if not fname.endswith(".md") or fname in ("index.md", "log.md"):
            continue
        with open(os.path.join(bundle, fname), encoding="utf-8") as f:
            text = f.read()
        meta, _body = parse_frontmatter(text)
        sha = hashlib.sha256(text.encode()).hexdigest()
        ref = meta.get("resource", "").strip()
        aid = None
        if ref:
            from . import search as search_mod
            aid = search_mod.resolve_ref(conn, ref)
        if aid is None:
            skipped += 1
            continue
        arow = conn.execute("SELECT meta FROM assets WHERE asset_id=?", (aid,)).fetchone()
        try:
            ameta = json.loads(arow["meta"]) if arow and arow["meta"] else {}
        except (ValueError, TypeError):
            ameta = {}
        if not isinstance(ameta, dict):
            ameta = {}
        if ameta.get("okf") == sha:
            skipped += 1
            continue
        ameta["okf"] = sha
        conn.execute("UPDATE assets SET meta=? WHERE asset_id=?",
                     (json.dumps(ameta, ensure_ascii=False), aid))
        desc = (meta.get("description") or "").strip()
        if desc:
            t = conn.execute("SELECT body FROM texts WHERE asset_id=?", (aid,)).fetchone()
            if not t or not (t["body"] or "").strip():
                extract_mod.write_body(conn, aid, desc)
                read += 1
        for tag in _flow_list(meta.get("tags", "")):
            if tag and tag.lower() != "asset":
                dbmod.add_tag(conn, aid, tag, source="manual")
                tagged += 1
        touched.append(aid)
    conn.commit()
    if touched:
        from . import search as search_mod
        search_mod.refresh_fts(conn, touched)
    return {"bundle": bundle, "descriptions_written": read,
            "tags_added": tagged, "skipped": skipped}