"""Search + query surface: facets, FTS5, tags; ref resolution; stats.

FTS maintenance (contentless, ``rowid = asset_id``): bodies live in
``texts.body`` (source of truth); ``upsert_fts_row`` / ``refresh_fts`` /
``reindex_fts`` keep the index in sync. Write sites that change tags call
``refresh_fts`` (scan refreshes every file; CLI/MCP tag + relations +
optimize-apply + import refresh the touched assets).

Free text — per whitespace term, each its own AND-combined group:
- len>=2 Latin: FTS5 probe ``"term"*`` (prefix). Probe hits AND-combine
  into one ``MATCH``; a miss becomes a LIKE fallback (P0-1).
- **CJK term (or ``--substring`` on any term): `(MATCH expr OR LIKE)`** —
  unicode61 tokenizes a CJK run whole, so the prefix probe only hits
  sentence-initial positions; mid-sentence terms were lost entirely
  (R12-1: 70-90% recall). The LIKE fallback (``%term%`` against
  ``locations.path`` + ``texts.body``) restores them; ``--substring``
  extends the always-LIKE behavior to Latin terms too.
- ``--expand``: each term is also matched (LIKE, incl. tags) against its
  ``tag_aliases`` targets + ``rules.SYNONYMS`` (bidirectional, editable
  CN/EN starter table) — the cross-language bridge (R12-2/D2).
- ``"`` inside a term is doubled for the FTS string; ``%``/``_``/``\\``
  escaped for LIKE (P0-2/P0-3).
- Ranking: weighted ``bm25(assets_fts, 5, 8, 2, 1)`` over path/tags/facets/
  body (R12-3: long doc bodies no longer drown tag-only media); LIKE-only
  rows sort last. Snippets are built in Python from ``texts.body`` for the
  final page only (P2-15).
- ``--media``: preset ``kind IN`` the visual/audio set; when a query runs
  unfiltered and returns zero media rows, ``media_hint()`` suggests it
  (D1; the CLI prints the hint, JSON carries ``hints``).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import defaultdict

from . import db as dbmod
from . import extract as extract_mod
from . import rules
from .model import norm_tag, split_tag

# D1/R12-3: the "usable as source material" kind preset + weighted bm25
# (columns: path, tags_text, facets_text, text_body — long doc bodies no
# longer drown tag-only media).
MEDIA_KINDS = ("photo", "plate", "image", "vector", "animation", "video",
               "font", "music")
BM25 = "bm25(assets_fts, 5.0, 8.0, 2.0, 1.0)"


def _as_list(v) -> list[str]:
    """--kind/--exclude-kind accept one value, comma-joined, or repeated.
    R14-6: commas split inside list elements too — argparse's append action
    always hands us a list, so `--kind photo,plate` used to arrive as one
    element ``'photo,plate'`` and fail the kind check."""
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    out: list[str] = []
    for x in v:
        out += [p.strip() for p in str(x).split(",") if p.strip()]
    return out


_CJK_RANGES = ((0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0xF900, 0xFAFF),
               (0x3040, 0x30FF), (0xAC00, 0xD7AF))


def _has_cjk(term: str) -> bool:
    return any(lo <= ord(ch) <= hi for ch in term for lo, hi in _CJK_RANGES)


def _like_frag(t: str, tags: bool = False) -> tuple[str, list[str]]:
    """LIKE membership fragment (path/body; +tags when expanding synonyms).
    Returns (sql, params) — caller embeds it inside one AND-combined group."""
    pat = "%" + like_escape(t) + "%"
    frag = ("(EXISTS (SELECT 1 FROM locations l3 WHERE l3.asset_id=a.asset_id "
            "AND l3.path LIKE ? ESCAPE '\\') "
            "OR EXISTS (SELECT 1 FROM texts t3 WHERE t3.asset_id=a.asset_id "
            "AND t3.body LIKE ? ESCAPE '\\'))")
    params = [pat, pat]
    if tags:
        frag = ("(" + frag
                + " OR EXISTS (SELECT 1 FROM asset_tags at3 JOIN tags t3b "
                  "ON t3b.tag_id=at3.tag_id WHERE at3.asset_id=a.asset_id "
                  "AND (t3b.name LIKE ? ESCAPE '\\' OR t3b.norm LIKE ? ESCAPE '\\" + "')))")
        params += [pat, pat]
    return frag, params


def expand_terms(conn: sqlite3.Connection, term: str) -> list[str]:
    """--expand (R12-2/D2): alias targets + SYNONYMS, bidirectional,
    deduped, term itself excluded."""
    out: list[str] = []
    n1 = norm_tag(term)
    for r in conn.execute(
        "SELECT t.name FROM tag_aliases al JOIN tags t ON t.tag_id=al.tag_id "
        "WHERE al.alias_norm=? ", (n1,)
    ):
        out.append(r["name"])
    for k, vs in rules.synonyms().items():
        if term == k or term in vs or norm_tag(term) in vs:
            out.append(k)
            out.extend(vs)
    seen, ded = set(), []
    for s in out:
        if s and s != term and s not in seen:
            seen.add(s)
            ded.append(s)
    return ded


def _hint_gate(filters: dict, rows: list) -> bool:
    """The hint only makes sense for an unfiltered free-text query that
    returned rows (D1/R14-1)."""
    return bool(filters.get("query") and rows
                and not filters.get("media") and not filters.get("category")
                and not _as_list(filters.get("kind"))
                and not _as_list(filters.get("exclude_kind")))


def media_hits(conn: sqlite3.Connection, *, query=None, substring=False,
               expand=False, **filters) -> int:
    """R14-1: count of MEDIA_KINDS hits over the FULL hit set (same filters
    + query terms, no pagination) — the zero-media hint must not lie about
    the page when the media hits are ranked below it."""
    conds, params = _filter_where(conn, **{
        k: v for k, v in filters.items()
        if k in ("category", "kind", "exclude_kind", "media", "subtype", "topic",
                 "project", "status", "lifecycle", "rating_min", "min_bytes",
                 "max_bytes", "has_dims", "root", "license", "publishable",
                 "tags", "tag_not", "tag_ns")})
    fts_conds, group_parts, like_parts, _ = _query_groups(conn, query, substring, expand)
    cond_sql, ps = [], []
    if group_parts:
        cond_sql += [s for s, _, _ in group_parts]
        ps += [p for _, ps_, _ in group_parts for p in ps_]
        cond_sql += [s for s, _ in like_parts]
        ps += [p for _, ps_ in like_parts for p in ps_]
        cond_sql += conds
        ps += params
    else:
        if fts_conds:
            cond_sql.append("assets_fts MATCH ?")
            ps.append(" AND ".join(fts_conds))
        cond_sql += [s for s, _ in like_parts]
        ps += [p for _, fp in like_parts for p in fp]
        cond_sql += conds
        ps += params
    cond_sql.append(f"a.kind IN ({','.join('?' * len(MEDIA_KINDS))})")
    ps += list(MEDIA_KINDS)
    join = " JOIN assets_fts ON assets_fts.rowid=a.asset_id" if fts_conds and not group_parts else ""
    return conn.execute(
        f"SELECT COUNT(*) FROM assets a{join} WHERE {' AND '.join(cond_sql)}", ps
    ).fetchone()[0]


def search_response(conn: sqlite3.Connection, **filters) -> dict:
    """R14-5: the one response shape for CLI --json and MCP search —
    {rows, hints, media_hits}. media_hits is the full-set count (R14-1),
    computed only when the hint gate applies (one COUNT). The hint goes
    through media_hint, which also checks the PAGE for media (a page that
    already shows media needs no nudge)."""
    rows = search(conn, **filters)
    mh = media_hits(conn, **filters) if _hint_gate(filters, rows) else None
    hint = (media_hint(filters.get("query"), rows, mh or 0,
                       category=filters.get("category"), kind=filters.get("kind"),
                       exclude_kind=filters.get("exclude_kind"),
                       media=bool(filters.get("media")),
                       tags=filters.get("tags"))
            if mh is not None else None)
    return {"rows": rows, "hints": [hint] if hint else [], "media_hits": mh}


def media_hint(query, rows, media_hits: int, *, category, kind, exclude_kind,
               media, tags=None) -> str | None:
    """D1/R14-1: an unfiltered free-text query whose PAGE has no media —
    counts the full hit set (media_hits) so the hint says how many are
    buried below the page (or honestly zero). R15-2: with a --tag filter
    active and zero media in the full set, the message also names the two
    ways that happens — a stale FTS index (English terms have no LIKE
    fallback, so drift is invisible for them while CJK still matches via
    texts.body) or a term with no coverage."""
    if not query or media or category or _as_list(kind) or _as_list(exclude_kind):
        return None
    if not rows:
        return None
    if any(r.get("kind") in MEDIA_KINDS for r in rows):
        return None
    if media_hits:
        return (f"{media_hits} media hits in the full result set — try --media "
                f"or --category photos|plates|svg")
    if tags:
        tl = ",".join(_as_list(tags))
        return (f"0 media hits among the {len(rows)} row(s) for --tag {tl!r} — "
                f"if you expected media here, the FTS index may be stale "
                f"(ae db check-fts) or the term lacks coverage "
                f"(ae tag alias add / synonyms.json)")
    return "0 media hits in the full result set — try --media or --category photos|plates|svg"


# ------------------------------------------------------------------ FTS text helpers

def like_escape(t: str) -> str:
    return t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_CAMEL_SPLIT_RE = re.compile(
    r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|[_\-.]+|(?<=[^A-Za-z])(?=[A-Z])"
)
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")


def split_identifiers(text: str) -> str:
    """camelCase/snake_case/kebab identifier split for FTS: ``getTimeline``
    contributes ``get timeline``, ``fig_01`` contributes ``fig 01`` (P2-12)."""
    toks: set[str] = set()
    for m in _WORD_RE.finditer(text):
        for part in _CAMEL_SPLIT_RE.split(m.group(0)):
            p = part.lower()
            if len(p) >= 2:
                toks.add(p)
    return " ".join(sorted(toks))


def _fts_text(body: str, ext: str | None) -> str:
    """Indexed body = raw body (+ split identifiers for code files)."""
    if body and ext and ext in extract_mod.CODE_EXTS:
        idents = split_identifiers(body)
        if idents:
            return body + " " + idents
    return body


def _fts_fields(conn: sqlite3.Connection, asset_id: int):
    path = dbmod.primary_path(conn, asset_id)  # C.2: single source
    tags_text = " ".join(
        r["name"]
        for r in conn.execute(
            """SELECT t.name FROM asset_tags at JOIN tags t ON t.tag_id=at.tag_id
                WHERE at.asset_id=?""",
            (asset_id,),
        )
    )
    a = conn.execute(
        "SELECT category, kind, subtype, topic, project, ext FROM assets WHERE asset_id=?",
        (asset_id,),
    ).fetchone()
    facets = (
        " ".join(
            str(a[k])
            for k in ("category", "kind", "subtype", "topic", "project", "ext")
            if a[k]
        )
        if a
        else ""
    )
    t = conn.execute("SELECT body FROM texts WHERE asset_id=?", (asset_id,)).fetchone()
    body = t["body"] if t and t["body"] else ""
    return path, tags_text, facets, body, (a["ext"] if a else None)


def upsert_fts_row(conn: sqlite3.Connection, asset_id: int) -> None:
    """Refresh one contentless FTS row (body read from texts.body)."""
    path, tags_text, facets, body, ext = _fts_fields(conn, asset_id)
    conn.execute("DELETE FROM assets_fts WHERE rowid=?", (asset_id,))
    conn.execute(
        "INSERT INTO assets_fts(rowid, asset_id, path, tags_text, facets_text, text_body) "
        "VALUES(?,?,?,?,?,?)",
        (asset_id, asset_id, path, tags_text, facets, _fts_text(body, ext)),
    )


def refresh_fts(conn: sqlite3.Connection, asset_ids) -> int:
    """Batch FTS refresh (deduped, order-preserving). Call after tag writes."""
    n = 0
    for aid in dict.fromkeys(asset_ids):
        upsert_fts_row(conn, aid)
        n += 1
    return n


def reindex_fts(conn: sqlite3.Connection) -> int:
    """Rebuild the whole index from texts.body + tags + facets (bodies are
    source of truth — no snapshot needed; the old content table is gone)."""
    conn.execute("DELETE FROM assets_fts")
    rows = conn.execute(
        """SELECT a.asset_id, a.ext,
                  COALESCE((SELECT l.path FROM locations l WHERE l.asset_id=a.asset_id AND l.is_primary=1 LIMIT 1),
                           (SELECT l.path FROM locations l WHERE l.asset_id=a.asset_id ORDER BY l.location_id LIMIT 1), '') AS path,
                  COALESCE((SELECT group_concat(t.name, ' ') FROM asset_tags at
                             JOIN tags t ON t.tag_id=at.tag_id WHERE at.asset_id=a.asset_id), '') AS tags_text,
                  trim(ifnull(a.category,'')||' '||ifnull(a.kind,'')||' '||ifnull(a.subtype,'')||' '
                       ||ifnull(a.topic,'')||' '||ifnull(a.project,'')||' '||ifnull(a.ext,'')) AS facets_text,
                  (SELECT t.body FROM texts t WHERE t.asset_id=a.asset_id) AS body
             FROM assets a ORDER BY a.asset_id"""
    )
    for r in rows:
        conn.execute(
            "INSERT INTO assets_fts(rowid, asset_id, path, tags_text, facets_text, text_body) "
            "VALUES(?,?,?,?,?,?)",
            (r["asset_id"], r["asset_id"], r["path"], r["tags_text"], r["facets_text"],
             _fts_text(r["body"] or "", r["ext"])),
        )
    try:
        conn.execute("INSERT INTO assets_fts(assets_fts) VALUES('optimize')")
    except sqlite3.Error:
        pass
    conn.commit()
    return conn.execute("SELECT COUNT(*) FROM assets_fts").fetchone()[0]


# ------------------------------------------------------------------ ref resolution

def resolve_ref(conn: sqlite3.Connection, ref) -> int | None:
    """asset_id | sha256 | path (absolute, root-relative, manifest id)."""
    s = str(ref).strip()
    if not s:
        return None
    if s.isdigit():
        r = conn.execute("SELECT asset_id FROM assets WHERE asset_id=?", (int(s),)).fetchone()
        return r["asset_id"] if r else None
    low = s.lower()
    if len(low) == 64 and all(c in "0123456789abcdef" for c in low):
        r = conn.execute("SELECT asset_id FROM assets WHERE sha256=?", (low,)).fetchone()
        return r["asset_id"] if r else None
    r = conn.execute(
        "SELECT asset_id FROM locations WHERE path=? ORDER BY is_primary DESC, location_id LIMIT 1",
        (s,),
    ).fetchone()
    if r:
        return r["asset_id"]
    for root in conn.execute("SELECT path FROM roots"):
        cand = os.path.join(root["path"], s)
        r = conn.execute(
            "SELECT asset_id FROM locations WHERE path=? ORDER BY is_primary DESC, location_id LIMIT 1",
            (cand,),
        ).fetchone()
        if r:
            return r["asset_id"]
    r = conn.execute(
        """SELECT asset_id FROM assets
            WHERE json_valid(meta) AND json_extract(meta, '$.manifest_id')=? LIMIT 1""",
        (s,),
    ).fetchone()
    return r["asset_id"] if r else None


# ------------------------------------------------------------------ search

def _mk_snippet(body: str | None, terms: list[str], width: int = 140) -> str:
    if not body:
        return ""
    low = body.lower()
    idx = -1
    for t in terms:
        idx = low.find(t.lower())
        if idx >= 0:
            break
    if idx < 0:
        return body[:width]
    start = max(0, idx - width // 3)
    return ("…" if start > 0 else "") + body[start: start + width]


def _validate_filters(conn: sqlite3.Connection, *, root, category, kind, subtype,
                      topic, project, status, lifecycle, license,
                      exclude_kind=None) -> None:
    """Enum-ish filters fail loudly on typos instead of returning empty (P1-11).
    kind/exclude_kind accept lists (D1); a --kind value that names a CATEGORY
    is accepted as one (R13-3: --kind photos ≡ --category photos)."""
    if root and not conn.execute(
        "SELECT 1 FROM roots WHERE name=? LIMIT 1", (root,)
    ).fetchone():
        raise ValueError(f"unknown root: {root!r} (ae root list)")
    for col, val in (("category", category), ("subtype", subtype),
                     ("topic", topic), ("project", project), ("status", status),
                     ("lifecycle", lifecycle)):
        if val and not conn.execute(
            f"SELECT 1 FROM assets WHERE {col}=? LIMIT 1", (val,)
        ).fetchone():
            raise ValueError(f"unknown {col}: {val!r} (no asset carries it)")
    for col, val in (("kind", kind), ("kind", exclude_kind)):
        for v in _as_list(val):
            ok = conn.execute(
                "SELECT 1 FROM assets WHERE kind=? LIMIT 1", (v,)
            ).fetchone() or conn.execute(
                "SELECT 1 FROM assets WHERE category=? LIMIT 1", (v,)
            ).fetchone()
            if not ok:
                raise ValueError(f"unknown {col}: {v!r} (no asset carries it)")
    if license and not conn.execute(
        "SELECT 1 FROM rights WHERE license=? LIMIT 1", (license,)
    ).fetchone():
        raise ValueError(f"unknown license: {license!r}")


def _filter_where(conn: sqlite3.Connection, *, category=None, kind=None,
                  exclude_kind=None, media=False, subtype=None, topic=None,
                  project=None, status=None, lifecycle=None, rating_min=None,
                  min_bytes=None, max_bytes=None, has_dims=False, root=None,
                  license=None, publishable=False, tags=None, tag_not=None,
                  tag_ns=None) -> tuple[list[str], list]:
    """The static filter + tag conditions (R10 refactor: shared by search(),
    media_hits(), and search_response() so the hint counts the FULL hit set,
    not the page — R14-1)."""
    where, params = [], []
    if category:
        where.append("a.category=?")
        params.append(category)
    # D1/R13-3: kind accepts lists; a value naming a CATEGORY filters category
    kinds = _as_list(kind)
    kind_vals = [v for v in kinds
                 if not conn.execute("SELECT 1 FROM assets WHERE category=? LIMIT 1", (v,)).fetchone()]
    cat_vals = [v for v in kinds if v not in kind_vals]
    if kind_vals:
        where.append(f"a.kind IN ({','.join('?' * len(kind_vals))})")
        params += kind_vals
    if cat_vals:
        where.append(f"a.category IN ({','.join('?' * len(cat_vals))})")
        params += cat_vals
    excl = _as_list(exclude_kind)
    if excl:
        where.append(f"a.kind NOT IN ({','.join('?' * len(excl))})")
        params += excl
    if media:
        where.append(f"a.kind IN ({','.join('?' * len(MEDIA_KINDS))})")
        params += list(MEDIA_KINDS)
    if subtype:
        where.append("a.subtype=?")
        params.append(subtype)
    if topic:
        where.append("a.topic=?")
        params.append(topic)
    if project:
        where.append("a.project=?")
        params.append(project)
    if status:
        where.append("a.status=?")
        params.append(status)
    else:
        # N3: assets that lost their last location (in-place supersede /
        # deletion) are ghosts in default results — no path to open. Opt in
        # with --status missing.
        where.append("a.status!='missing'")
    if lifecycle:
        where.append("a.lifecycle=?")
        params.append(lifecycle)
    if rating_min is not None:
        where.append("a.rating IS NOT NULL AND a.rating>=?")
        params.append(rating_min)
    if min_bytes is not None:
        where.append("a.bytes>=?")
        params.append(min_bytes)
    if max_bytes is not None:
        where.append("a.bytes<=?")
        params.append(max_bytes)
    if has_dims:
        where.append("a.width IS NOT NULL AND a.height IS NOT NULL")
    if root:
        where.append(
            """EXISTS (SELECT 1 FROM locations l2 JOIN roots r2 ON r2.root_id=l2.root_id
                        WHERE l2.asset_id=a.asset_id AND r2.name=?)"""
        )
        params.append(root)
    if license:
        where.append(
            "EXISTS (SELECT 1 FROM rights rt WHERE rt.asset_id=a.asset_id AND rt.license=?)"
        )
        params.append(license)
    if publishable:
        where.append(
            "EXISTS (SELECT 1 FROM rights rt2 WHERE rt2.asset_id=a.asset_id AND rt2.publishable=1)"
        )

    def tag_frag(name: str):
        ns, local = split_tag(name)
        norm = norm_tag(local)
        use_ns = ns if ns != "tag" else tag_ns
        if use_ns:
            frag = "(t2.namespace=? AND t2.norm=?)"
            tp: list = [use_ns, norm]
        else:
            frag = "(t2.norm=?)"
            tp = [norm]
        # R5-1: the alias clause must join INSIDE the parens — an unwrapped
        # OR escaped the EXISTS's asset_id correlation and made the clause
        # true for every asset once any alias existed (and --tag-not 0).
        frag = f"({frag} OR t2.tag_id IN " \
               f"(SELECT tag_id FROM tag_aliases WHERE alias_norm IN (?,?)))"
        tp += [norm_tag(name), norm]
        return frag, tp

    tag_conds = []
    for name in tags or []:
        frag, tp = tag_frag(name)
        tag_conds.append(
            "EXISTS (SELECT 1 FROM asset_tags at2 JOIN tags t2 ON t2.tag_id=at2.tag_id "
            f"WHERE at2.asset_id=a.asset_id AND {frag})"
        )
        params += tp
    for name in tag_not or []:
        frag, tp = tag_frag(name)
        tag_conds.append(
            "NOT EXISTS (SELECT 1 FROM asset_tags at2 JOIN tags t2 ON t2.tag_id=at2.tag_id "
            f"WHERE at2.asset_id=a.asset_id AND {frag})"
        )
        params += tp
    return where + tag_conds, params


def _query_groups(conn: sqlite3.Connection, query, substring: bool,
                  expand: bool) -> tuple[list, list, list, list]:
    """The query-term conditions (R10 refactor; R12-1): one AND-combined
    group per term. Latin len>=2: probe -> MATCH, miss -> LIKE (P0-1
    semantics). CJK (or --substring): (MATCH OR LIKE) per term. --expand
    adds synonym LIKEs (path/body/tags) inside the term's group."""
    fts_conds: list[str] = []          # bare Latin probe hits (AND-combined)
    group_parts: list[tuple[str, list, str | None]] = []  # (sql, params, fts expr|None)
    like_parts: list[tuple[str, list]] = []
    all_terms: list[str] = []
    if query:
        for term in query.split():
            tt = term.strip().strip('"')
            if not tt:
                continue
            all_terms.append(tt)
            expr = ('"' + tt.replace('"', '""') + '"*') if len(tt) >= 2 else None  # P0-2
            probe = None
            if expr:
                probe = conn.execute(
                    "SELECT 1 FROM assets_fts WHERE assets_fts MATCH ? LIMIT 1", (expr,)
                ).fetchone()
            syns = expand_terms(conn, tt) if expand else []
            if expr and (_has_cjk(tt) or substring):
                # R12-1 group: FTS probe OR LIKE (OR synonyms). The MATCH
                # lives in its own subquery — FTS5 rejects "MATCH in the
                # requested context" inside an OR-branch of a join WHERE.
                g = ["a.asset_id IN (SELECT rowid FROM assets_fts WHERE assets_fts MATCH ?)"]
                gp = [expr]
                frag, fp = _like_frag(tt)
                g.append(frag); gp += fp
                for s in syns:
                    frag, fp = _like_frag(s, tags=True)
                    g.append(frag); gp += fp
                group_parts.append(("(" + " OR ".join(g) + ")", gp, expr))
            elif probe:
                fts_conds.append(expr)
            else:
                frag, fp = _like_frag(tt)
                if syns:
                    extra, xp = [], []
                    for s in syns:
                        frag2, fp2 = _like_frag(s, tags=True)
                        extra.append(frag2); xp += fp2
                    frag = "(" + frag + " OR " + " OR ".join(extra) + ")"
                    fp = fp + xp
                like_parts.append((frag, fp))
    return fts_conds, group_parts, like_parts, all_terms

def search(conn: sqlite3.Connection, query: str | None = None, tags: list[str] | None = None,
           tag_ns: str | None = None, tag_not: list[str] | None = None,
           category: str | None = None, kind=None,
           subtype: str | None = None, topic: str | None = None,
           project: str | None = None, root: str | None = None,
           license: str | None = None, status: str | None = None,
           lifecycle: str | None = None, rating_min: float | None = None,
           min_bytes: int | None = None, max_bytes: int | None = None,
           has_dims: bool = False, publishable: bool = False,
           exclude_kind=None, media: bool = False,
           substring: bool = False, expand: bool = False,
           limit: int = 20, offset: int = 0) -> list[dict]:
    _validate_filters(conn, root=root, category=category, kind=kind, subtype=subtype,
                      topic=topic, project=project, status=status, lifecycle=lifecycle,
                      license=license, exclude_kind=exclude_kind)
    conds, params = _filter_where(
        conn, category=category, kind=kind, exclude_kind=exclude_kind, media=media,
        subtype=subtype, topic=topic, project=project, status=status,
        lifecycle=lifecycle, rating_min=rating_min, min_bytes=min_bytes,
        max_bytes=max_bytes, has_dims=has_dims, root=root, license=license,
        publishable=publishable, tags=tags, tag_not=tag_not, tag_ns=tag_ns)

    fts_conds, group_parts, like_parts, all_terms = _query_groups(
        conn, query, substring, expand)

    page: list[dict] = []
    if group_parts or fts_conds or like_parts:
        # Two assemblies:
        #  A) bare Latin probes only — the proven join + outer-MATCH + bm25
        #     fast path (unchanged shape).
        #  B) any OR-group present — membership via per-term groups, score
        #     via a correlated scalar bm25 subquery (LIKE-only rows score
        #     NULL and sort last).
        use_b = bool(group_parts)
        if use_b:
            all_exprs = fts_conds + [e for _, _, e in group_parts if e]
            conds_sql = ([s for s, _, _ in group_parts]
                         + [s for s, _ in like_parts] + conds)
            q_params = ([p for _, ps, _ in group_parts for p in ps]
                        + [p for _, ps in like_parts for p in ps])
            if all_exprs:
                score_sql = (
                    f"(SELECT {BM25} FROM assets_fts WHERE assets_fts.rowid=a.asset_id "
                    f"AND assets_fts MATCH ?) AS score"
                )
                score_params: list = [" AND ".join(all_exprs)]
            else:
                score_sql, score_params = "NULL AS score", []
            where_sql = " WHERE " + " AND ".join(conds_sql)
            sql = (
                f"SELECT a.asset_id, {score_sql} FROM assets a{where_sql}"
                " ORDER BY score IS NULL, score, a.asset_id LIMIT ? OFFSET ?"
            )
            for r in conn.execute(sql, score_params + q_params + params
                                  + [limit, offset]):
                page.append({"asset_id": r["asset_id"], "score": r["score"], "snippet": ""})
        else:
            q_conds, q_params = [], []
            if fts_conds:
                # NB: no table alias — FTS5 ``MATCH`` in a join needs the
                # real table name (``alias MATCH ?`` -> "no such column").
                q_conds.append("assets_fts MATCH ?")
                q_params.append(" AND ".join(fts_conds))
            for frag, fp in like_parts:
                q_conds.append(frag)
                q_params += fp
            all_conds = q_conds + conds
            where_sql = (" WHERE " + " AND ".join(all_conds)) if all_conds else ""
            join_sql = " JOIN assets_fts ON assets_fts.rowid=a.asset_id" if fts_conds else ""
            score_sql = f"{BM25} AS score" if fts_conds else "NULL AS score"
            order_sql = f" ORDER BY {BM25}" if fts_conds else " ORDER BY a.asset_id"
            sql = (
                f"SELECT a.asset_id, {score_sql} FROM assets a{join_sql}"
                f"{where_sql}{order_sql} LIMIT ? OFFSET ?"
            )
            for r in conn.execute(sql, q_params + params + [limit, offset]):
                page.append({"asset_id": r["asset_id"], "score": r["score"], "snippet": ""})
    else:
        where_sql = (" WHERE " + " AND ".join(conds)) if conds else ""
        sql = (
            f"SELECT a.asset_id, NULL AS score FROM assets a{where_sql}"
            " ORDER BY a.asset_id LIMIT ? OFFSET ?"
        )
        for r in conn.execute(sql, params + [limit, offset]):
            page.append({"asset_id": r["asset_id"], "score": None, "snippet": ""})

    ids = [p["asset_id"] for p in page]

    # snippets for the final page only, from texts.body (P2-15)
    if ids and all_terms:
        qmarks = ",".join("?" * len(ids))
        bodies = {
            r["asset_id"]: r["body"]
            for r in conn.execute(
                f"SELECT asset_id, body FROM texts WHERE asset_id IN ({qmarks}) "
                "AND body IS NOT NULL",
                ids,
            )
        }
        for p in page:
            p["snippet"] = _mk_snippet(bodies.get(p["asset_id"]), all_terms)

    out: list[dict] = []
    if ids:
        qmarks = ",".join("?" * len(ids))
        asset_rows = {
            r["asset_id"]: dict(r)
            for r in conn.execute(
                f"""SELECT a.asset_id, a.sha256, a.bytes, a.ext, a.category, a.kind, a.subtype,
                           a.topic, a.project, a.status, a.lifecycle, a.rating,
                           a.width, a.height, a.duration_ms,
                           COALESCE((SELECT l.path FROM locations l WHERE l.asset_id=a.asset_id AND l.is_primary=1 LIMIT 1),
                                    (SELECT l.path FROM locations l WHERE l.asset_id=a.asset_id ORDER BY l.location_id LIMIT 1), '') AS path
                      FROM assets a WHERE a.asset_id IN ({qmarks})""",
                ids,
            )
        }
        tags_by: dict[int, list] = defaultdict(list)
        for r in conn.execute(
            f"""SELECT at.asset_id, t.name FROM asset_tags at JOIN tags t ON t.tag_id=at.tag_id
                 WHERE at.asset_id IN ({qmarks}) ORDER BY t.namespace, t.name""",
            ids,
        ):
            tags_by[r["asset_id"]].append(r["name"])
        for p in page:
            row = dict(asset_rows.get(p["asset_id"], {"asset_id": p["asset_id"]}))
            row["tags"] = tags_by.get(p["asset_id"], [])
            row["score"] = p["score"]
            row["snippet"] = p["snippet"]
            out.append(row)
    return out


# ------------------------------------------------------------------ asset bundle

def _rel_endpoint(conn: sqlite3.Connection, asset_id: int) -> dict:
    r = conn.execute(
        "SELECT asset_id, sha256 FROM assets WHERE asset_id=?", (asset_id,)
    ).fetchone()
    return {
        "asset_id": asset_id,
        "sha256": r["sha256"] if r else None,
        "path": dbmod.primary_path(conn, asset_id),
    }


def asset_bundle(conn: sqlite3.Connection, ref) -> dict | None:
    """Full asset record: row + locations + tags + relations (both directions)
    + work membership + rights + provenance + texts head + meta."""
    asset_id = resolve_ref(conn, ref)
    if asset_id is None:
        return None
    a = conn.execute("SELECT * FROM assets WHERE asset_id=?", (asset_id,)).fetchone()
    asset = dict(a)
    try:
        asset["meta"] = json.loads(asset["meta"]) if asset["meta"] else {}
    except (ValueError, TypeError):
        pass
    asset["locations"] = [
        dict(r)
        for r in conn.execute(
            """SELECT l.location_id, l.path, r.name AS root, l.inode, l.size, l.mtime_ns,
                      l.is_primary, l.note
                 FROM locations l LEFT JOIN roots r ON r.root_id=l.root_id
                WHERE l.asset_id=? ORDER BY l.location_id""",
            (asset_id,),
        )
    ]
    from . import db as dbmod

    asset["tags"] = dbmod.tags_of(conn, asset_id)
    rels = []
    for r in conn.execute(
        "SELECT * FROM relations WHERE src_id=? ORDER BY relation_id", (asset_id,)
    ):
        d = dict(r)
        d["direction"] = "out"
        d["target"] = _rel_endpoint(conn, r["dst_id"])
        rels.append(d)
    for r in conn.execute(
        "SELECT * FROM relations WHERE dst_id=? ORDER BY relation_id", (asset_id,)
    ):
        d = dict(r)
        d["direction"] = "in"
        d["source"] = _rel_endpoint(conn, r["src_id"])
        rels.append(d)
    asset["relations"] = rels
    asset["works"] = [
        dict(w)
        for w in conn.execute(
            """SELECT w.work_id, w.title, w.kind, w.status, wp.role, wp.position
                 FROM work_parts wp JOIN works w ON w.work_id=wp.work_id
                WHERE wp.asset_id=? ORDER BY w.work_id""",
            (asset_id,),
        )
    ]
    rt = conn.execute("SELECT * FROM rights WHERE asset_id=?", (asset_id,)).fetchone()
    asset["rights"] = dict(rt) if rt else None
    asset["provenance"] = [
        dict(p)
        for p in conn.execute(
            "SELECT * FROM provenance WHERE asset_id=?", (asset_id,)
        )
    ]
    t = conn.execute(
        "SELECT kind, chars, truncated, extracted_at, body FROM texts WHERE asset_id=?",
        (asset_id,),
    ).fetchone()
    asset["text"] = None
    if t:
        full = t["body"] or ""
        asset["text"] = {
            "kind": t["kind"],
            "chars": t["chars"],
            "truncated": t["truncated"],
            "extracted_at": t["extracted_at"],
            "head": full[:500],
        }
    return asset


# ------------------------------------------------------------------ stats

def stats(conn: sqlite3.Connection) -> dict:
    def count(sql: str) -> int:
        return conn.execute(sql).fetchone()[0]

    return {
        "assets": count("SELECT COUNT(*) FROM assets"),
        "locations": count("SELECT COUNT(*) FROM locations"),
        "tags": count("SELECT COUNT(*) FROM tags"),
        "asset_tags": count("SELECT COUNT(*) FROM asset_tags"),
        "works": count("SELECT COUNT(*) FROM works WHERE status='active'"),
        "work_parts": count("SELECT COUNT(*) FROM work_parts"),
        "relations": count("SELECT COUNT(*) FROM relations"),
        "collections": count("SELECT COUNT(*) FROM collections"),
        "fts_rows": count("SELECT COUNT(*) FROM assets_fts"),
        "bytes": count("SELECT COALESCE(SUM(bytes),0) FROM assets"),
        "by_root": [
            dict(r)
            for r in conn.execute(
                """SELECT r.name AS root, COUNT(l.location_id) AS locations,
                          COALESCE(SUM(a.bytes),0) AS bytes
                     FROM roots r LEFT JOIN locations l ON l.root_id=r.root_id
                     LEFT JOIN assets a ON a.asset_id=l.asset_id
                    GROUP BY r.root_id ORDER BY r.root_id"""
            )
        ],
        "by_category": [
            dict(r)
            for r in conn.execute(
                """SELECT COALESCE(category,'(none)') AS category, COUNT(*) AS n,
                          COALESCE(SUM(bytes),0) AS bytes
                     FROM assets GROUP BY category ORDER BY n DESC"""
            )
        ],
        "by_kind": [
            dict(r)
            for r in conn.execute(
                "SELECT COALESCE(kind,'(none)') AS kind, COUNT(*) AS n FROM assets "
                "GROUP BY kind ORDER BY n DESC"
            )
        ],
        "by_lifecycle": [
            dict(r)
            for r in conn.execute(
                "SELECT lifecycle, COUNT(*) AS n FROM assets GROUP BY lifecycle ORDER BY n DESC"
            )
        ],
        "by_status": [
            dict(r)
            for r in conn.execute(
                "SELECT status, COUNT(*) AS n FROM assets GROUP BY status ORDER BY n DESC"
            )
        ],
        "proposals": [
            dict(r)
            for r in conn.execute(
                "SELECT state, COUNT(*) AS n FROM optimize_proposals GROUP BY state"
            )
        ],
    }