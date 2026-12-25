"""OKF (Open Knowledge Format) description-layer exchange (appendix G.4).

The DB stays the source of truth — OKF is a mirror shape: one Markdown file
per asset with YAML-ish frontmatter (``type: Asset``, title, description,
tags, resource, sources[], status) + an ``index.md`` navigation page built
from facet counts. Zero dependencies: the frontmatter is a two-key-per-line
subset (scalars + flow lists), parsed and emitted by hand — no pyyaml.

  ``ae export-okf [--root R] [--only-tagged] [--out DIR]``  → mirror out
  ``ae adopt-okf <DIR>``                                     → read back

Adopt is idempotent: description → ``texts.body`` only when the body is
empty (never clobbers extracted text; ``--overwrite`` replaces — R14-2),
tags → manual tags (counted new-only — R14-4), and ``meta.okf`` records
``{"sha", "desc_written"}`` so a re-adopt of an unchanged file is a no-op
while a desc-skipped file stays reprocessable under ``--overwrite``. Files
are found recursively (R14-3); ``|``/``>`` block scalars parse properly.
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
from .model import norm_tag, split_tag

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


_BLOCK_RE = re.compile(r"^[|>][+-]?\d*$")
_UNESCAPE = {"n": "\n", "t": "\t", "\\": "\\", '"': '"'}


def _unquote(v: str) -> str:
    """Undo ``_yaml_scalar``'s quoting: strip one layer of matching quotes
    and resolve its ``\\\\`` / ``\\"`` (plus common control) escapes —
    without this, a desc containing a quote re-adopts with ``\\"`` in the
    body and never matches the export echo (R14-2)."""
    if len(v) < 2 or v[0] != v[-1] or v[0] not in "\"'":
        return v
    inner = v[1:-1]
    if v[0] == "'":
        return inner.replace("''", "'")
    out: list[str] = []
    i = 0
    while i < len(inner):
        c = inner[i]
        if c == "\\" and i + 1 < len(inner):
            out.append(_UNESCAPE.get(inner[i + 1], "\\" + inner[i + 1]))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Minimal OKF frontmatter reader: scalars, flow lists, and YAML block
    scalars (R14-3: ``key: |`` / ``>`` with indented continuation lines —
    literal keeps newlines, folded joins with spaces; chomping indicators
    accepted, clip behaviour). Without this a block-scalar description was
    written to texts.body as the literal ``'|'``."""
    meta: dict = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            lines = text[3:end].splitlines()
            i = 0
            while i < len(lines):
                m = _KIND_RE.match(lines[i].strip())
                if not m:
                    i += 1
                    continue
                key, val = m.group(1), m.group(2).strip()
                if _BLOCK_RE.match(val):
                    indent = len(lines[i]) - len(lines[i].lstrip())
                    block: list[str] = []
                    i += 1
                    while i < len(lines):
                        raw = lines[i]
                        if raw.strip() == "" or (len(raw) - len(raw.lstrip())) > indent:
                            block.append(raw[indent + 2:] if len(raw) > indent + 2
                                        else raw.strip())
                            i += 1
                        else:
                            break
                    while block and block[-1].strip() == "":
                        block.pop()
                    meta[key] = ("\n".join(block) if val[0] == "|"
                                 else " ".join(x for x in block if x.strip()))
                    continue
                meta[key] = _unquote(val)
                i += 1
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


def adopt_okf(conn: sqlite3.Connection, bundle: str, overwrite: bool = False) -> dict:
    """Read a bundle back: description → texts.body, tags → manual tags.
    Idempotent via meta.okf sha256 per file. Descriptions write only into
    EMPTY bodies by default (never clobbers extracted text); ``--overwrite``
    lets a maintained bundle replace existing descriptions (R14-2) and
    non-empty skips are counted (``skipped_nonempty``). Files are found
    RECURSIVELY — OKF bundles are hierarchical (R14-3)."""
    bundle = os.path.abspath(os.path.expanduser(bundle))
    read = skipped = tagged = skipped_nonempty = 0
    touched: list[int] = []
    files: list[str] = []
    for dirpath, _dirnames, fnames in os.walk(bundle):
        for fname in sorted(fnames):
            if fname.endswith(".md") and fname not in ("index.md", "log.md"):
                files.append(os.path.join(dirpath, fname))
    for fpath in sorted(files):
        with open(fpath, encoding="utf-8") as f:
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
        # R14-2: the guard records whether the description was actually
        # written — a file whose desc was skipped-nonempty must still be
        # reprocessable under --overwrite (the sha alone can't tell).
        # Legacy v1 stored the bare sha string.
        okf_state = ameta.get("okf")
        if isinstance(okf_state, str):
            okf_state = {"sha": okf_state, "desc_written": True}
        if (isinstance(okf_state, dict) and okf_state.get("sha") == sha
                and (not overwrite or okf_state.get("desc_written", True))):
            skipped += 1
            continue
        desc = (meta.get("description") or "").strip()
        desc_written = True
        if desc:
            t = conn.execute("SELECT body FROM texts WHERE asset_id=?", (aid,)).fetchone()
            cur = (t["body"] or "").strip() if t else ""
            if not cur:
                extract_mod.write_body(conn, aid, desc)
                read += 1
            elif overwrite:
                # R14-2: the bundle's desc wins — but an engine echo
                # (desc == body, or the export's fold+truncation of it:
                # body.strip().replace("\n"," ")[:300]+"…") is not an
                # edit; rewriting those would truncate every long body
                # on a full-export --overwrite.
                flat = cur.replace("\n", " ")
                echo = desc == flat or (len(flat) > 300 and desc == flat[:300] + "…")
                if not echo:
                    extract_mod.write_body(conn, aid, desc)
                    read += 1
                else:
                    # echo: the body already carries this desc (within the
                    # export's truncation) — no desc work pending, so
                    # desc_written stays True and later --overwrite runs
                    # sha-skip these files instead of re-reading them
                    skipped_nonempty += 1
            else:
                skipped_nonempty += 1
                desc_written = False
        ameta["okf"] = {"sha": sha, "desc_written": desc_written}
        conn.execute("UPDATE assets SET meta=? WHERE asset_id=?",
                     (json.dumps(ameta, ensure_ascii=False), aid))
        for tag in _flow_list(meta.get("tags", "")):
            if tag and tag.lower() != "asset":
                # R14-4: count only NEW tags (add_tag is idempotent and
                # returns nothing — the old code counted every line). The
                # norm must be computed the way ensure_tag computes it:
                # "ns:local" splits first (a flat exported name like
                # "style:gothic" would otherwise miss the stored norm
                # "gothic" and inflate the count on every re-adopt).
                _ns, local = split_tag(tag)
                exists = conn.execute(
                    """SELECT 1 FROM asset_tags at2 JOIN tags t2 ON t2.tag_id=at2.tag_id
                        WHERE at2.asset_id=? AND t2.norm=?""",
                    (aid, norm_tag(local)),
                ).fetchone()
                if not exists:
                    dbmod.add_tag(conn, aid, tag, source="manual")
                    tagged += 1
        touched.append(aid)
    conn.commit()
    if touched:
        from . import search as search_mod
        search_mod.refresh_fts(conn, touched)
        conn.commit()  # R15-1: post-refresh FTS writes need their own
        # commit (same rollback-on-close bug as adopt.py)
    return {"bundle": bundle, "descriptions_written": read,
            "tags_added": tagged, "skipped_nonempty": skipped_nonempty,
            "skipped": skipped}