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
- Ranking (R13 §2.3): score = ``bm25(assets_fts, 5, 8, 2, 1)`` +
  ``bm25(assets_desc_fts, 8)``, NULL only when neither index matched
  (R12-3: long doc bodies no longer drown tag-only media); the LIKE-only
  tier ranks by ``_rank_score`` (per-term idf × field evidence: tag >
  path > body, batched into a temp table — R18-6) instead of
  ``asset_id``. CJK terms also probe the description-layer bigram index
  (``bigram_tokens``/``bigram_phrase``, schema v3) so mid-run CJK
  matches score via bm25. Snippets are built in Python from
  ``texts.body`` for the final page only (P2-15).
- ``--media``/``--hero``: kind presets; CURATED hero rows (photo/plate/
  vector with a tag, description, or non-hash name — R18-1) get the ×2
  prior under either. ``media_hint()`` covers every zero-media shape —
  buried media, zero media (fetch externally), stale index, missing
  coverage, zero rows (D1/R14-1/R16-1/R17-4; the CLI prints the hint,
  JSON carries ``hints``/``media_hits``/``hero_hits``).
- ``--curated`` (R18-2): tag ∨ description ∨ rating — the "someone
  looked at this" set; bulk exports and unexamined caches fall out.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
from collections import defaultdict

from . import db as dbmod
from . import extract as extract_mod
from . import near as near_mod
from . import rules
from . import session as session_mod
from .model import norm_tag, split_tag

# D1/R12-3: the "usable as source material" kind preset + weighted bm25
# (columns: path, tags_text, facets_text, text_body — long doc bodies no
# longer drown tag-only media).
MEDIA_KINDS = ("photo", "plate", "image", "vector", "animation", "video",
               "font", "music")
# R17-1: the "real source material" tier inside --media — book figures
# (kind=image) bury photo/plate/vector otherwise (Paris: photo 54 ranked
# 33rd of 340 media hits). The media/hero preset multiplies hero rows'
# scores by 2 (negative bm25 -> more negative -> ranked higher).
HERO_KINDS = ("photo", "plate", "vector")

# R18-1: a hero row must also carry a curation signal — a tag, a
# description (manifest/OKF/caption), or a non-hash file name. Hash-named
# bulk exports (manim SVG caches, preview dumps) match any query whose
# term appears in their PATH and would otherwise out-rank real material.
_HASH_RUN = "".join("[0-9a-fA-F]" for _ in range(10))


def _hero_curated_sql() -> str:
    return (
        "(a.kind IN ('photo','plate','vector') AND ("
        "EXISTS (SELECT 1 FROM asset_tags hc WHERE hc.asset_id=a.asset_id)"
        " OR a.meta LIKE '%\"manifest_desc\"%'"
        " OR a.meta LIKE '%\"okf\"%'"
        " OR a.meta LIKE '%\"caption\"%'"
        f" OR NOT EXISTS (SELECT 1 FROM locations hl WHERE hl.asset_id=a.asset_id"
        f" AND hl.path GLOB '*{_HASH_RUN}*')))")


# R18-2: the curation filter — tag, description, or rating.
_CURATED_COND = ("(EXISTS (SELECT 1 FROM asset_tags cc WHERE cc.asset_id=a.asset_id)"
                 " OR a.meta LIKE '%\"manifest_desc\"%'"
                 " OR a.meta LIKE '%\"okf\"%'"
                 " OR a.meta LIKE '%\"caption\"%'"
                 " OR a.rating IS NOT NULL)")

BM25 = "bm25(assets_fts, 5.0, 8.0, 2.0, 1.0)"
BM25_DESC = "bm25(assets_desc_fts, 8.0)"
# Evidence weights for the LIKE-only rank score (R13 §2.3): mirror the
# bm25 column weights — a term in a tag name beats a path beat a body.
EV_TAG, EV_PATH, EV_BODY = 8.0, 5.0, 1.0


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


def _is_cjk(ch: str) -> bool:
    return any(lo <= ord(ch) <= hi for lo, hi in _CJK_RANGES)


def bigram_tokens(text: str) -> str:
    """Index side of the description-layer bigram index (R13 §2.2/§2.3):
    each CJK run becomes its overlapping 2-char bigrams (space-joined, so
    unicode61 keeps them as separate tokens); everything else passes
    through. ``玫瑰窗`` -> ``玫瑰 瑰窗`` — a query bigram phrase then
    matches mid-run, which the whole-run unicode61 token cannot."""
    out: list[str] = []
    run: list[str] = []
    word: list[str] = []

    def flush_run() -> None:
        if len(run) == 1:
            out.append(run[0])
        elif run:
            out.extend(run[i] + run[i + 1] for i in range(len(run) - 1))
        run.clear()

    def flush_word() -> None:
        if word:
            out.append("".join(word))
            word.clear()

    for ch in text:
        if _is_cjk(ch):
            flush_word()
            run.append(ch)
        else:
            flush_run()
            word.append(ch)
    flush_run()
    flush_word()
    return " ".join(out)


def bigram_phrase(term: str) -> str | None:
    """Query side: CJK runs -> adjacency-joined bigram phrases
    (``玫瑰窗`` -> ``"玫瑰" "瑰窗"``); multiple runs AND-joined; None when
    no run has length >= 2 (single chars stay on the LIKE path)."""
    parts: list[str] = []
    run: list[str] = []

    def flush() -> None:
        if len(run) >= 2:
            parts.append(" ".join(f'"{run[i] + run[i + 1]}"'
                                  for i in range(len(run) - 1)))
        run.clear()

    for ch in term:
        if _is_cjk(ch):
            run.append(ch)
        else:
            flush()
    flush()
    return " AND ".join(parts) if parts else None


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


def _preset_gate(filters: dict) -> bool:
    """Free-text query without category/kind/exclude filters (R17-1) —
    the shape media_hits/hero_hits describe. Rows may be EMPTY: a
    zero-row --media query is exactly when the agent needs the count
    (R16-1/R17-4)."""
    return bool(filters.get("query")
                and not filters.get("category")
                and not _as_list(filters.get("kind"))
                and not _as_list(filters.get("exclude_kind")))


_HIT_FILTER_KEYS = ("category", "kind", "exclude_kind", "media", "hero",
                    "subtype", "topic", "project", "status", "lifecycle",
                    "rating_min", "min_bytes", "max_bytes", "has_dims",
                    "root", "license", "publishable", "tags", "tag_not",
                    "tag_ns", "curated",
                    "min_width", "max_width", "min_height", "max_height",
                    "orient", "era", "medium")


def _hit_count(conn: sqlite3.Connection, kinds, *, query=None,
               substring=False, expand=False, exact=False, curated=False,
               hero_curated=False, **filters) -> int:
    """Count of `kinds` over the FULL hit set (same filters + query terms,
    no pagination) — media_hits (R14-1) and hero_hits (R17-1) share this;
    ``kinds=None`` drops the kind test (R21 P1-1: the filter-diagnosis
    re-count).
    ``curated`` adds the R18-2 filter (tag/description/rating);
    ``hero_curated`` swaps the kind test for the R18-1 hero signal
    (kind + curation signal incl. the non-hash name) — hero_hits counts
    the rows the x2 prior would actually lift."""
    conds, params = _filter_where(conn, **{
        k: v for k, v in filters.items() if k in _HIT_FILTER_KEYS})
    fts_conds, group_parts, like_parts, _, _, _ = _query_groups(
        conn, query, substring, expand, exact)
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
    if hero_curated:
        cond_sql.append(_hero_curated_sql())
    else:
        if kinds:
            cond_sql.append(f"a.kind IN ({','.join('?' * len(kinds))})")
            ps += list(kinds)
        if curated:
            cond_sql.append(_CURATED_COND)
    join = (" JOIN assets_fts ON assets_fts.rowid=a.asset_id"
            if fts_conds and not group_parts else "")
    return conn.execute(
        f"SELECT COUNT(*) FROM assets a{join} WHERE {' AND '.join(cond_sql)}", ps
    ).fetchone()[0]


def media_hits(conn: sqlite3.Connection, *, query=None, substring=False,
               expand=False, exact=False, **filters) -> int:
    """R14-1: count of MEDIA_KINDS hits over the FULL hit set — the
    zero-media hint must not lie about the page when the media hits are
    ranked below it."""
    return _hit_count(conn, MEDIA_KINDS, query=query, substring=substring,
                      expand=expand, exact=exact, **filters)


def hero_hits(conn: sqlite3.Connection, *, query=None, substring=False,
              expand=False, exact=False, **filters) -> int:
    """R17-1/R17-4: count of CURATED hero rows over the full set — 'of 340
    media hits only 1 is real material'. R18-1: the count carries the
    curation signal, so hash-named SVG caches stop inflating it (a query
    whose terms only match bulk-export paths reports 0 heroes, which is
    exactly the hint that tells the agent to fetch externally)."""
    return _hit_count(conn, HERO_KINDS, query=query, substring=substring,
                      expand=expand, exact=exact, hero_curated=True, **filters)


# R21 P1-1: the narrowing filters — when one of these empties a zero-row
# result, the hint must say "the filter", not "the corpus lacks this
# subject" (the 8-round misjudge class: --era on a db with zero meta.era
# values returned 0 rows + "fetch externally")
_NARROW_KEYS = ("era", "medium", "orient", "min_width", "max_width",
                "min_height", "max_height", "publishable", "license",
                "curated", "rating_min")


def search_response(conn: sqlite3.Connection, **filters) -> dict:
    """R14-5: the one response shape for CLI --json and MCP search —
    {rows, hints, media_hits, hero_hits}. media_hits = full-set media
    count (R14-1); hero_hits = full-set hero count under a media/hero
    preset (R17-1/R17-4). Hints go through media_hint, which covers the
    page check, the zero-row guidance (R16-1) and the fetch-vs-buried
    distinction (R17-4)."""
    rows = search(conn, **filters)
    preset = bool(filters.get("media") or filters.get("hero"))
    gate = _hint_gate(filters, rows)
    pgate = _preset_gate(filters)
    mh = media_hits(conn, **filters) if (gate or (preset and pgate)) else None
    hh = hero_hits(conn, **filters) if (preset and pgate) else None
    hints: list[str] = []
    # R18 P0-4: the identity line goes first — "the environment is the
    # first filter" (a manual init once persisted a /tmp db and every
    # search on the machine returned 0 rows for two rounds)
    try:
        dbp = conn.execute("PRAGMA database_list").fetchone()[2]
        n = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        hints.append(f"using db {dbp} ({n} assets)")
    except sqlite3.Error:
        pass
    # R21 P1-1 / R22 N6: the filter diagnosis is computed BEFORE the
    # coverage hint — when a narrowing filter (or --exact) emptied the
    # result, the diagnosis REPLACES media_hint's generic "the corpus
    # lacks this subject (fetch externally …)" advice instead of merely
    # ranking ahead of it (the review's shape: a correct diagnosis with
    # "fetch externally" still appended below it)
    diag: list[str] = []
    narrow = [k for k in _NARROW_KEYS if filters.get(k)]
    sub = {k: v for k, v in filters.items()
           if k not in _NARROW_KEYS
           and k not in ("query", "substring", "expand", "exact",
                         "limit", "offset")}
    if not rows and filters.get("query") and (gate or pgate):
        if narrow:
            n = _hit_count(conn, None, query=filters["query"],
                           substring=filters.get("substring", False),
                           expand=filters.get("expand", False),
                           exact=filters.get("exact", False), **sub)
            if n:
                names = ", ".join("--" + k.replace("_", "-") for k in narrow)
                diag.append(f"{n} rows without {names} — the filter, not "
                            f"the corpus, emptied the result")
        for k in ("era", "medium"):
            if filters.get(k):
                cnt = conn.execute(
                    f"SELECT COUNT(*) FROM assets WHERE "
                    f"json_extract(meta, '$.{k}') IS NOT NULL").fetchone()[0]
                if cnt == 0:
                    diag.append(f"meta.{k} has 0 values in this db — "
                                f"ae annotate <ref> --meta "
                                f"'{{\"{k}\": …}}' first "
                                f"(ae facets --field {k} shows the vocabulary)")
        if filters.get("publishable"):
            na = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
            nr = conn.execute("SELECT COUNT(*) FROM rights").fetchone()[0]
            diag.append(f"--publishable: {nr}/{na} assets have a rights row "
                        f"— assets without one count as not publishable "
                        f"(ae report rights)")
        if filters.get("exact"):
            n = _hit_count(conn, None, query=filters["query"],
                           substring=filters.get("substring", False),
                           expand=filters.get("expand", False),
                           exact=False, **sub)
            if n:
                diag.append(f"{n} rows without --exact — the exact-token "
                            f"filter emptied the result")
        if diag:
            # hints[0] is the db identity line — the diagnosis follows it
            hints[1:1] = diag
    # R16-1: the hint also fires on ZERO rows (media_hint's rows==[]
    # branch) — the gate is query+shape, not "counts exist"
    hint = (media_hint(filters.get("query"), rows, mh, hh,
                       category=filters.get("category"),
                       kind=filters.get("kind"),
                       exclude_kind=filters.get("exclude_kind"),
                       tags=filters.get("tags"),
                       suppress_coverage=bool(diag))
            if (filters.get("query") and (gate or pgate)) else None)
    if hint:
        hints.append(hint)
    # R22 N5: prefix-only terms — under THESE filters a query term has
    # prefix hits but no whole-word hits (the Francis shape: the 304
    # whole-word book rows drop out under --hero, and francisco-rizi
    # tops the page). The hint says the page is prefix matches; the
    # demote CASE already ordered the class by token shape.
    if rows and filters.get("query") and not filters.get("exact"):
        pw: list[str] = []
        for term in filters["query"].split():
            tt = term.strip().strip('"')
            if len(tt) < 2 or _has_cjk(tt):
                continue
            if not _hit_count(conn, None, query=tt,
                              substring=filters.get("substring", False),
                              expand=filters.get("expand", False), **sub):
                continue
            if not _hit_count(conn, None, query=tt, exact=True,
                              substring=filters.get("substring", False),
                              expand=filters.get("expand", False), **sub):
                pw.append(tt)
        if pw:
            hints.append(
                "no whole-word hit for "
                + ", ".join(f"'{t}'" for t in pw)
                + " under these filters — the top rows are prefix matches "
                  "(why:substring); whole-word hits rank above them, "
                  "--exact requires them")
    # R18 P2 (agent feedback ⑩): zero-row guidance beyond the generic
    # branch — the top tags/categories of the corpus + --expand advice.
    # Same gate as media_hint: kind/category shapes carry their own
    # semantics and stay quiet.
    if not rows and filters.get("query") and (gate or pgate):
        extra: list[str] = []
    # R21 P1-6: namespace coverage — a --tag/--subject filter naming a
    # namespace with 0 tags in this db (the empty `subject:` namespace
    # used to return a silent 0 rows; fires with or without a query)
    if not rows:
        used_ns = {(str(t).split(":", 1)[0] if ":" in str(t) else "tag")
                   for t in (filters.get("tags") or [])} - {"tag"}
        if used_ns:
            ns_counts = {r["namespace"]: r["n"] for r in conn.execute(
                "SELECT namespace, COUNT(*) AS n FROM tags "
                "GROUP BY namespace")}
            for ns in sorted(used_ns):
                if not ns_counts.get(ns):
                    hints.append(
                        f"{ns}: namespace has 0 tags in this db (namespaces: "
                        f"{', '.join(sorted(ns_counts)) or '—'}) — create "
                        f"with ae tag add <ref> {ns}:… (ae tag bulk for a "
                        f"batch)")
                    break
    if not rows and filters.get("query") and (gate or pgate):
        top = [r["name"] for r in conn.execute(
            "SELECT t.name FROM asset_tags at JOIN tags t ON t.tag_id=at.tag_id "
            "GROUP BY at.tag_id ORDER BY COUNT(*) DESC, t.name LIMIT 5")]
        if top:
            extra.append("top tags: " + ", ".join(top))
        cats = [r["category"] for r in conn.execute(
            "SELECT category FROM assets WHERE category IS NOT NULL "
            "GROUP BY category ORDER BY COUNT(*) DESC LIMIT 3")]
        if cats:
            extra.append("categories: " + ", ".join(cats))
        if filters.get("expand"):
            def _syn_count(term: str) -> int:
                s = list(expand_terms(conn, term))
                if term.endswith("s") and len(term) > 3:
                    stem = term[:-1]
                    s += [x for x in [stem] + expand_terms(conn, stem)
                          if x not in s]
                return len(s)
            n_syn = sum(_syn_count(t.strip().strip('"'))
                        for t in filters["query"].split())
            extra.append(f"--expand added {n_syn} synonym/stem variants — "
                         f"still 0 rows (ae report synonyms lists dead "
                         f"vocabulary)")
        elif len(filters["query"].split()) == 1 and not narrow:
            extra.append("single term — try --expand")
        if extra:
            hints.append("zero rows — " + "; ".join(extra))
    return {"rows": rows, "hints": hints,
            "media_hits": mh, "hero_hits": hh}


def _hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _asset_dhash(conn: sqlite3.Connection, asset_id: int,
                 path: str | None) -> int | None:
    """meta.dhash when cached, else compute from the file (raster exts
    only) — scan does not precompute dhash; `ae near` computes on demand."""
    r = conn.execute("SELECT meta FROM assets WHERE asset_id=?",
                     (asset_id,)).fetchone()
    try:
        meta = json.loads(r["meta"]) if r and r["meta"] else {}
    except (ValueError, TypeError):
        meta = {}
    v = meta.get("dhash") if isinstance(meta, dict) else None
    if isinstance(v, int):
        return v
    if path and os.path.splitext(path)[1].lower() in near_mod.IMAGE_EXTS \
            and os.path.exists(path):
        try:
            return near_mod.dhash(path)
        except Exception:
            return None
    return None


def _fold_diverse(conn: sqlite3.Connection, rows: list[dict],
                  threshold: int = 5, stem: bool = False) -> list[dict]:
    """R18 P1 (--diverse) + R21 P1-8: greedy near-dup folding in rank
    order. Signals: dHash within `threshold` (the `ae similar` metric),
    the same provenance source_path, a part-of/variant-of relation edge —
    and, with --diverse-stem only (R22 N2), tag Jaccard >= 0.8 with an
    >= 8-char filename-stem prefix. The kept row carries `also: [ids]`
    — folded, not vanished (the sheet cell says so too).

    R22 N2 — why stem is opt-in: on a real corpus the tag+stem signal
    cannot tell same-work crops (the Aquinas quadrant photos: identical
    tag sets, dHash 30+ apart, distinct source_paths) from a chapter's
    figure series (figure-2-1..2-10: the SAME shape — identical tags,
    dHash 20-35, distinct source_paths). No threshold separates them;
    the opt-in IS the discriminator — the agent who knows these are
    crops of one work asks for it."""
    if len(rows) < 2:
        return rows
    ids = [r["asset_id"] for r in rows]
    qm = ",".join("?" * len(ids))
    dhs = {r["asset_id"]: _asset_dhash(conn, r["asset_id"], r.get("path"))
           for r in rows}
    prov = {r["asset_id"]: r["source_path"] for r in conn.execute(
        f"SELECT asset_id, source_path FROM provenance "
        f"WHERE asset_id IN ({qm}) AND source_path IS NOT NULL", ids)}
    rel: set[tuple[int, int]] = set()
    for r in conn.execute(
            f"SELECT src_id, dst_id FROM relations WHERE type IN "
            f"('part-of','variant-of') "
            f"AND (src_id IN ({qm}) OR dst_id IN ({qm}))", ids + ids):
        rel.add((r["src_id"], r["dst_id"]))

    def folds(a: dict, b: dict) -> bool:
        da, db_ = dhs.get(a["asset_id"]), dhs.get(b["asset_id"])
        if (da is not None and db_ is not None
                and _hamming(da, db_) <= threshold):
            return True
        pa, pb = prov.get(a["asset_id"]), prov.get(b["asset_id"])
        if pa is not None and pa == pb:
            return True
        ia, ib = a["asset_id"], b["asset_id"]
        if (ia, ib) in rel or (ib, ia) in rel:
            return True
        ta = {t.casefold() for t in (a.get("tags") or []) if t}
        tb = {t.casefold() for t in (b.get("tags") or []) if t}
        if stem and ta and tb and len(ta & tb) / len(ta | tb) >= 0.8:
            # leading numbering strips first — "22_boom-met-…" and
            # "24_boom-met-…" ARE the same work's crops (the number is
            # the plate order, not the subject)
            sa = re.sub(r"^[^a-z]+", "", os.path.splitext(
                os.path.basename(a.get("path") or ""))[0].casefold())
            sb = re.sub(r"^[^a-z]+", "", os.path.splitext(
                os.path.basename(b.get("path") or ""))[0].casefold())
            if len(os.path.commonprefix([sa, sb])) >= 8:
                return True
        return False

    kept: list[dict] = []
    out: list[dict] = []
    for row in rows:
        for k in kept:
            if folds(k, row):
                k.setdefault("also", []).append(row["asset_id"])
                break
        else:
            kept.append(row)
            out.append(row)
    return out


def _attach_why(conn: sqlite3.Connection, out: list[dict], all_terms: list[str],
                bodies: dict, syn_map: dict | None) -> None:
    """R18 P1 (agent feedback ②): per-row `why` — which field, tag,
    description or synonym produced the hit. "score -26 vs -61" is not
    agent-consumable; the reason list is. `curated` rides along as a row
    field (the hydration SELECT computes it)."""
    ids = [r["asset_id"] for r in out]
    qmarks = ",".join("?" * len(ids))
    desc_by: dict[int, str] = {}
    for r in conn.execute(
            f"SELECT asset_id, meta FROM assets WHERE asset_id IN ({qmarks})", ids):
        try:
            meta = json.loads(r["meta"]) if r["meta"] else {}
        except (ValueError, TypeError):
            meta = {}
        if isinstance(meta, dict):
            desc_by[r["asset_id"]] = json.dumps(
                [meta.get("manifest_desc"), meta.get("okf")], ensure_ascii=False)
    terms_l = [t.casefold() for t in all_terms]
    for row in out:
        aid = row["asset_id"]
        why: list[str] = []
        path_l = (row.get("path") or "").casefold()
        body_l = (bodies.get(aid) or "").casefold()
        desc_l = desc_by.get(aid, "").casefold()
        tags = row.get("tags") or []
        tags_l = [(tg or "").casefold() for tg in tags]
        for tl in terms_l:
            if not tl:
                continue
            for tg, tgl in zip(tags, tags_l):
                if tl in tgl or tgl in tl:
                    why.append(f"tag:{tg}")
                    break
        if syn_map:
            for orig, syns in syn_map.items():
                for s in syns:
                    sl = s.casefold()
                    if (any(sl in x for x in (body_l, path_l, desc_l))
                            or any(sl in tgl for tgl in tags_l)):
                        why.append(f"synonym:{orig}→{s}")
                        break
        if any(tl and tl in path_l for tl in terms_l):
            why.append("path")
        if any(tl and tl in body_l for tl in terms_l):
            why.append("body")
        if desc_l and any(tl and tl in desc_l for tl in terms_l):
            why.append("desc")
        if row.get("score") is None:
            why.append("like")
        seen: set = set()
        row["why"] = [w for w in why if not (w in seen or seen.add(w))]


def media_hint(query, rows, media_hits: int | None,
               hero_hits: int | None, *, category, kind, exclude_kind,
               tags=None, suppress_coverage: bool = False) -> str | None:
    """D1/R14-1/R16-1/R17-4: one hint builder for every zero-media shape.
    - zero rows: --tag guidance (R16-1) or coverage/external-fetch
    - media/hero preset: media_hits==0 -> corpus lacks the subject, fetch
      externally (R17-4a); hero_hits==0 -> book figures dominate, use
      --hero (R17-4b); hero buried below the page -> --hero
    - plain: page shows media -> silent; media_hits>0 -> try --media;
      --tag active -> stale index or missing coverage (R15-2); else ->
      R17-4a"""
    if not query or category or _as_list(kind) or _as_list(exclude_kind):
        return None
    if not rows:
        if tags:
            tl = ",".join(_as_list(tags))
            return (f"0 rows for --tag {tl!r} + query — no asset has both; "
                    f"check the tag (ae tags --query {tl}), try --expand / "
                    f"synonyms.json, or the index is stale (ae db check-fts)")
        if suppress_coverage:
            # R22 N6: the filter diagnosis already fired above — it
            # replaces the generic coverage/fetch advice, not appends
            return None
        return ("0 rows — the term may lack coverage (ae tags --query / "
                "--expand / synonyms.json) or the corpus lacks this subject "
                "(fetch externally: curl + ae import --license --credit)")
    if hero_hits is not None:
        if not media_hits:
            return ("0 media hits in the full result set — the corpus likely "
                    "lacks this subject; broaden the query or fetch externally "
                    "(curl + ae import --license --credit)")
        if not hero_hits:
            return (f"{media_hits} media hits, none hero (photo/plate/vector) "
                    f"— book figures dominate; try --hero or "
                    f"--kind photo,plate,vector")
        if not any(r.get("kind") in HERO_KINDS for r in rows):
            return f"{hero_hits} hero hits buried below the page — try --hero"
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
    return ("0 media hits in the full result set — the corpus likely lacks "
            "this subject; broaden the query, --expand, or fetch externally "
            "(curl + ae import --license --credit)")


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


def _desc_text(conn: sqlite3.Connection, asset_id: int) -> str | None:
    """Description-layer membership (R13 §2.3): adopted descriptions
    (``meta.manifest_desc`` / ``meta.okf``) + tags + path, CJK-bigrammed.
    Book bodies stay on LIKE — the index is the few-MB description layer,
    not the 151 MB corpus. None when the asset is not in the layer."""
    row = conn.execute("SELECT meta FROM assets WHERE asset_id=?",
                       (asset_id,)).fetchone()
    if not row or not row["meta"]:
        return None
    try:
        meta = json.loads(row["meta"])
    except (ValueError, TypeError):
        return None
    if not isinstance(meta, dict) or (meta.get("manifest_desc") is None
                                      and meta.get("okf") is None):
        return None
    path, tags_text, _facets, body, _ext = _fts_fields(conn, asset_id)
    return bigram_tokens(f"{body} {tags_text} {path}")


def upsert_desc_row(conn: sqlite3.Connection, asset_id: int) -> None:
    """Refresh one description-layer bigram row (delete-when-not-in-layer:
    membership flips when a manifest/OKF adoption writes the meta)."""
    text = _desc_text(conn, asset_id)
    conn.execute("DELETE FROM assets_desc_fts WHERE rowid=?", (asset_id,))
    if text:
        conn.execute("INSERT INTO assets_desc_fts(rowid, desc_text) VALUES(?,?)",
                     (asset_id, text))


def reindex_desc(conn: sqlite3.Connection) -> int:
    """Rebuild the description-layer bigram index (v3 migration + 
    ``ae db reindex-fts``). A fresh DB reaches it mid-migration: v2's
    reindex runs before v3 creates the table — skip, v3 populates."""
    has = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='assets_desc_fts'"
    ).fetchone()
    if not has:
        return 0
    conn.execute("DELETE FROM assets_desc_fts")
    n = 0
    ids = [r["asset_id"] for r in conn.execute(
        """SELECT asset_id FROM assets WHERE
              json_extract(meta,'$.manifest_desc') IS NOT NULL
              OR json_extract(meta,'$.okf') IS NOT NULL""")]
    for aid in ids:
        text = _desc_text(conn, aid)
        if text:
            conn.execute("INSERT INTO assets_desc_fts(rowid, desc_text) "
                         "VALUES(?,?)", (aid, text))
            n += 1
    return n


def refresh_fts(conn: sqlite3.Connection, asset_ids) -> int:
    """Batch FTS refresh (deduped, order-preserving). Call after tag
    writes — keeps assets_fts AND the description-layer index in sync
    (R15-1: both must be committed by the caller)."""
    n = 0
    for aid in dict.fromkeys(asset_ids):
        upsert_fts_row(conn, aid)
        upsert_desc_row(conn, aid)
        n += 1
    return n


def edit_tags(conn: sqlite3.Connection, aid: int, action: str, tags: list[str],
              *, note=None, namespace=None) -> int:
    """Commit a manual CLI/MCP tag edit and its index updates together."""
    removed = 0
    with conn:
        if action == "add":
            for name in tags:
                dbmod.add_tag(conn, aid, name, source="manual", note=note, namespace=namespace)
        elif action == "remove":
            removed = sum(dbmod.remove_tag(conn, aid, name) for name in tags)
        else:
            raise ValueError(f"unknown tag action: {action}")
        refresh_fts(conn, [aid])
    return removed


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
    reindex_desc(conn)  # R13 §2.3: description-layer bigram index too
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
    # Normalize only path candidates, keeping exact refs and manifest IDs intact.
    candidate = s.replace(os.altsep, os.sep) if os.altsep else s
    for root in conn.execute("SELECT path FROM roots"):
        cand = os.path.join(root["path"], candidate)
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
                      exclude_kind=None, orient=None) -> None:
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
    lics = _as_list(license)
    if lics and not any(
            conn.execute(
                "SELECT 1 FROM rights WHERE license=? LIMIT 1", (v,)
            ).fetchone() for v in lics):
        # P1-11 typo guard; a multi-value list tolerates one value the
        # corpus never used (R18: --license CC0,PD)
        raise ValueError(f"unknown license: {lics!r}")
    if orient and orient not in ("portrait", "landscape", "square"):
        raise ValueError(
            f"unknown orient: {orient!r} (portrait|landscape|square)")


def _filter_where(conn: sqlite3.Connection, *, category=None, kind=None,
                  exclude_kind=None, media=False, hero=False, subtype=None, topic=None,
                  project=None, status=None, lifecycle=None, rating_min=None,
                  min_bytes=None, max_bytes=None, has_dims=False, root=None,
                  license=None, publishable=False, tags=None, tag_not=None,
                  tag_ns=None, curated=False,
                  min_width=None, max_width=None,
                  min_height=None, max_height=None, orient=None,
                  era=None, medium=None) -> tuple[list[str], list]:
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
    if hero:
        # R17-1: explicit entry = the media preset narrowed to hero kinds
        where.append(f"a.kind IN ({','.join('?' * len(HERO_KINDS))})")
        params += list(HERO_KINDS)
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
    # R18 P1 (agent feedback ⑤): dims/orient filters — pure SQL over the
    # columns the extractors already fill
    if min_width is not None:
        where.append("a.width IS NOT NULL AND a.width>=?")
        params.append(min_width)
    if max_width is not None:
        where.append("a.width IS NOT NULL AND a.width<=?")
        params.append(max_width)
    if min_height is not None:
        where.append("a.height IS NOT NULL AND a.height>=?")
        params.append(min_height)
    if max_height is not None:
        where.append("a.height IS NOT NULL AND a.height<=?")
        params.append(max_height)
    if orient == "portrait":
        where.append("a.width IS NOT NULL AND a.height IS NOT NULL AND a.width<a.height")
    elif orient == "landscape":
        where.append("a.width IS NOT NULL AND a.height IS NOT NULL AND a.width>a.height")
    elif orient == "square":
        where.append("a.width IS NOT NULL AND a.height IS NOT NULL AND a.width=a.height")
    # R18 P1 (agent feedback ⑤): era/medium live in meta JSON (annotate
    # --meta '{"era": …, "medium": …}'); json_extract, free-form values
    if era:
        where.append("json_extract(a.meta, '$.era')=?")
        params.append(era)
    if medium:
        where.append("json_extract(a.meta, '$.medium')=?")
        params.append(medium)
    if root:
        where.append(
            """EXISTS (SELECT 1 FROM locations l2 JOIN roots r2 ON r2.root_id=l2.root_id
                        WHERE l2.asset_id=a.asset_id AND r2.name=?)"""
        )
        params.append(root)
    lics = _as_list(license)
    if lics:
        # R18 P1: multi-value license (comma-joined or repeated)
        where.append(
            "EXISTS (SELECT 1 FROM rights rt WHERE rt.asset_id=a.asset_id "
            f"AND rt.license IN ({','.join('?' * len(lics))}))"
        )
        params += lics
    if publishable:
        where.append(
            "EXISTS (SELECT 1 FROM rights rt2 WHERE rt2.asset_id=a.asset_id AND rt2.publishable=1)"
        )
    if curated:
        # R18-2: tag, description, or rating — the "someone looked at this"
        # set; bulk exports and unexamined caches fall out.
        where.append(_CURATED_COND)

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
                  expand: bool, exact: bool = False) -> tuple[list, list, list, list, list, list]:
    """The query-term conditions (R10 refactor; R12-1): one AND-combined
    group per term. Latin len>=2: probe -> MATCH, miss -> LIKE (P0-1
    semantics). CJK (or --substring): (MATCH OR LIKE) per term. --expand
    adds synonym LIKEs (path/body/tags) inside the term's group, plus a
    light plural stem (students -> student, R21 P2-2).
    Returns (fts_conds, group_parts, like_parts, all_terms, desc_phrases,
    subdrop) — desc_phrases are the CJK bigram phrases for the
    description-layer index (R13 §2.3), OR-joined into the score
    subquery; subdrop is the R21 P1-9 (term, exact_expr) list for Latin
    terms whose prefix match ALSO has whole-word hits — rows matching
    only via the prefix get demoted + why:substring."""
    fts_conds: list[str] = []          # bare Latin probe hits (AND-combined)
    group_parts: list[tuple[str, list, str | None]] = []  # (sql, params, fts expr|None)
    like_parts: list[tuple[str, list]] = []
    all_terms: list[str] = []
    desc_phrases: list[str] = []
    subdrop: list[tuple[str, str]] = []

    def _collect_subdrop(t: str, expr_: str | None) -> None:
        """R21 P1-9 / R22 N5: a term whose prefix match ALSO has
        whole-word hits — rows matching only via the prefix get demoted
        + why:substring. Collected from EVERY probe-hit branch: R22 N5
        found it wired into exactly one (probe-hit, no-synonyms, no
        substring), so --expand/--substring silently lost the demotion."""
        if exact or not expr_:
            return
        ex = expr_[:-1] if expr_.endswith("*") else expr_
        if ex and conn.execute(
                "SELECT 1 FROM assets_fts WHERE assets_fts MATCH ? LIMIT 1",
                (ex,)).fetchone():
            subdrop.append((t, ex))

    if query:
        for term in query.split():
            tt = term.strip().strip('"')
            if not tt:
                continue
            all_terms.append(tt)
            expr = ('"' + tt.replace('"', '""') + '"*') if len(tt) >= 2 else None  # P0-2
            if exact and expr:
                # R18 P1: --exact — token/phrase match without the prefix
                # wildcard (Francis must not rank francisco-rizi first)
                expr = expr[:-1]
            probe = None
            if expr:
                probe = conn.execute(
                    "SELECT 1 FROM assets_fts WHERE assets_fts MATCH ? LIMIT 1", (expr,)
                ).fetchone()
            syns = expand_terms(conn, tt) if expand else []
            if expand and tt.endswith("s") and len(tt) > 3:
                # R21 P2-2: the light plural stem — "students" also tries
                # "student" AND its vocabulary (the stem alone missed the
                # scholastic bridge; 7/122 terms were dead in a real db)
                stem = tt[:-1]
                extra = [stem] + [s for s in expand_terms(conn, stem)
                                  if s != stem]
                syns = syns + [s for s in extra if s not in syns]
            if expr and (_has_cjk(tt) or substring):
                # R12-1 group: FTS probe OR LIKE (OR synonyms). The MATCH
                # lives in its own subquery — FTS5 rejects "MATCH in the
                # requested context" inside an OR-branch of a join WHERE.
                g = ["a.asset_id IN (SELECT rowid FROM assets_fts WHERE assets_fts MATCH ?)"]
                gp = [expr]
                bp = bigram_phrase(tt)
                if bp:
                    # R13 §2.3: the description-layer bigram index scores
                    # mid-run CJK matches via bm25 instead of the LIKE scan
                    g.insert(0, "a.asset_id IN (SELECT rowid FROM assets_desc_fts "
                                "WHERE assets_desc_fts MATCH ?)")
                    gp.insert(0, bp)
                    desc_phrases.append(bp)
                frag, fp = _like_frag(tt)
                g.append(frag); gp += fp
                for s in syns:
                    frag, fp = _like_frag(s, tags=True)
                    g.append(frag); gp += fp
                group_parts.append(("(" + " OR ".join(g) + ")", gp, expr))
                _collect_subdrop(tt, expr)
            elif probe:
                if syns:
                    # R21 P2-2: --expand must bridge even when the probe
                    # hits — the term's own tokens match but the page
                    # (e.g. under --media) comes back empty, and the
                    # synonyms ARE the point (student -> scholastic).
                    # Group form: MATCH membership OR syns LIKEs.
                    g = ["a.asset_id IN (SELECT rowid FROM assets_fts "
                         "WHERE assets_fts MATCH ?)"]
                    gp = [expr]
                    for s in syns:
                        frag, fp = _like_frag(s, tags=True)
                        g.append(frag)
                        gp += fp
                    group_parts.append(("(" + " OR ".join(g) + ")", gp, expr))
                    _collect_subdrop(tt, expr)
                else:
                    fts_conds.append(expr)
                    # R21 P1-9: the whole-word probe — when "francis"
                    # matches as a token too, prefix-only rows
                    # ("Francis" -> francisco-rizi) get demoted
                    # instead of winning
                    _collect_subdrop(tt, expr)
            elif not exact:
                # R18: --exact suppresses the LIKE-only tier for Latin
                # terms — exact means index tokens, not substrings
                frag, fp = _like_frag(tt)
                if syns:
                    extra, xp = [], []
                    for s in syns:
                        frag2, fp2 = _like_frag(s, tags=True)
                        extra.append(frag2); xp += fp2
                    frag = "(" + frag + " OR " + " OR ".join(extra) + ")"
                    fp = fp + xp
                like_parts.append((frag, fp))
            else:
                # R21: --exact with a probe MISS — the term must match
                # via index tokens and cannot (the LIKE tier is
                # suppressed), so the AND-combined group kills the query
                # instead of silently vanishing (a vanishing term used
                # to match EVERYTHING — the pre-R21 behavior)
                like_parts.append(("1=0", []))
    return (fts_conds, group_parts, like_parts, all_terms, desc_phrases,
            subdrop)


def _rank_score(conn: sqlite3.Connection, terms: list[str],
                hero_preset: bool) -> tuple[str, list]:
    """R13 §2.3: synthetic score for the LIKE-only tier — idf x field
    evidence (tag name > path > body, weights mirroring the bm25 columns),
    so the 86-91% of CJK hits that carry no bm25 score rank by evidence
    instead of asset_id. idf via a per-term MATCH COUNT (fts5vocab is not
    compiled into the bundled sqlite).

    R18-6: the evidence is fetched ONCE per term into a temp table
    (INSERT..SELECT with the idf x weight baked in) instead of three
    per-row EXISTS LIKE scans — the per-row version cost 0.4 s on top of
    a 1,100-row CJK query; this version turns those scans into one
    indexed SUM lookup per row. The caller drops the table after the
    page query; a leaked table self-heals on the next call."""
    n_all = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    conn.execute("DROP TABLE IF EXISTS _rank_ev")
    conn.execute("CREATE TEMP TABLE _rank_ev "
                 "(asset_id INTEGER NOT NULL, ev REAL NOT NULL)")
    conn.execute("CREATE INDEX _rank_ev_ix ON _rank_ev(asset_id)")
    for tt in terms:
        expr = ('"' + tt.replace('"', '""') + '"*') if len(tt) >= 2 else None
        n = 0
        if expr:
            try:
                n = conn.execute(
                    "SELECT COUNT(*) FROM assets_fts WHERE assets_fts MATCH ?",
                    (expr,)).fetchone()[0]
            except sqlite3.Error:
                n = 0
        idf = math.log(1.0 + (n_all - n + 0.5) / (n + 0.5))
        pat = "%" + like_escape(tt) + "%"
        conn.execute(
            "INSERT INTO _rank_ev SELECT at4.asset_id, ? "
            "FROM asset_tags at4 JOIN tags t4 ON t4.tag_id=at4.tag_id "
            "WHERE t4.name LIKE ? ESCAPE '\\' OR t4.norm LIKE ? ESCAPE '\\' "
            "GROUP BY at4.asset_id", (idf * EV_TAG, pat, pat))
        conn.execute(
            "INSERT INTO _rank_ev SELECT l4.asset_id, ? FROM locations l4 "
            "WHERE l4.path LIKE ? ESCAPE '\\' GROUP BY l4.asset_id",
            (idf * EV_PATH, pat))
        conn.execute(
            "INSERT INTO _rank_ev SELECT t4.asset_id, ? FROM texts t4 "
            "WHERE t4.body LIKE ? ESCAPE '\\' GROUP BY t4.asset_id",
            (idf * EV_BODY, pat))
    sql = ("(SELECT COALESCE(SUM(ev), 0) FROM _rank_ev "
           "WHERE _rank_ev.asset_id = a.asset_id)")
    if hero_preset:
        # R18-1: the prior applies to curated hero rows only
        sql = f"(CASE WHEN {_hero_curated_sql()} THEN 2.0 ELSE 1.0 END) * ({sql})"
    return sql, []


def search(conn: sqlite3.Connection, query: str | None = None, tags: list[str] | None = None,
           tag_ns: str | None = None, tag_not: list[str] | None = None,
           category: str | None = None, kind=None,
           subtype: str | None = None, topic: str | None = None,
           project: str | None = None, root: str | None = None,
           license: str | None = None, status: str | None = None,
           lifecycle: str | None = None, rating_min: float | None = None,
           min_bytes: int | None = None, max_bytes: int | None = None,
           has_dims: bool = False, publishable: bool = False,
           exclude_kind=None, media: bool = False, hero: bool = False,
           curated: bool = False,
           substring: bool = False, expand: bool = False,
           exact: bool = False, diverse: bool = False,
           diverse_threshold: int = 5, diverse_stem: bool = False,
           min_width: int | None = None, max_width: int | None = None,
           min_height: int | None = None, max_height: int | None = None,
           orient: str | None = None,
           era: str | None = None, medium: str | None = None,
           limit: int = 20, offset: int = 0) -> list[dict]:
    _validate_filters(conn, root=root, category=category, kind=kind, subtype=subtype,
                      topic=topic, project=project, status=status, lifecycle=lifecycle,
                      license=license, exclude_kind=exclude_kind, orient=orient)
    conds, params = _filter_where(
        conn, category=category, kind=kind, exclude_kind=exclude_kind, media=media,
        hero=hero, curated=curated,
        subtype=subtype, topic=topic, project=project, status=status,
        lifecycle=lifecycle, rating_min=rating_min, min_bytes=min_bytes,
        max_bytes=max_bytes, has_dims=has_dims, root=root, license=license,
        publishable=publishable, tags=tags, tag_not=tag_not, tag_ns=tag_ns,
        min_width=min_width, max_width=max_width,
        min_height=min_height, max_height=max_height, orient=orient,
        era=era, medium=medium)

    fts_conds, group_parts, like_parts, all_terms, desc_phrases, subdrop = (
        _query_groups(conn, query, substring, expand, exact))

    # R17-1: the media/hero preset multiplies hero rows' scores by 2 —
    # negative bm25 -> more negative -> ranked higher (Paris: photo 54
    # 33rd -> 1st among 340 media hits, no regression elsewhere).
    hero_preset = bool(media or hero)
    # R18-1: the x2 prior applies to CURATED hero rows only — a tag, a
    # description, or a non-hash name. R21 P2-1: the preset also orders
    # curated hero rows ABOVE uncurated ones (hash-named SVG caches stop
    # taking the top-5) and marks the rest why:uncurated.
    hero_mult = (f"(CASE WHEN {_hero_curated_sql()} "
                 "THEN 2.0 ELSE 1.0 END) * " if hero_preset else "")
    hero_tier = (f"(CASE WHEN {_hero_curated_sql()} THEN 0 ELSE 1 END), "
                 if hero_preset else "")
    # R21 P1-9: whole-word beats substring — when a Latin term's prefix
    # match also has whole-word hits, rows matching ONLY via the prefix
    # get the score halved (and why:substring)
    demote_sql = ""
    demote_params: list = []
    if subdrop and not exact:
        # R22 N5: per-term CASE — whole-word rows keep 1.0; prefix-only
        # rows get 0.5 plus a tiny length-difference nudge (the review's
        # cheapest shape ranking: within the demoted class, a prefix
        # token closer in length to the term ranks first; bm25 ties
        # break by word shape, not asset_id). R22 N5 also lifted the
        # `not substring` gate — --substring/--expand keep the demotion.
        parts: list[str] = []
        for tt, e in subdrop:
            parts.append(
                "CASE WHEN a.asset_id IN (SELECT rowid FROM assets_fts "
                "WHERE assets_fts MATCH ?) THEN 1.0 "
                "ELSE 0.5 + 0.0001 * MAX(10 - COALESCE((SELECT "
                "MIN(ABS(LENGTH(t6.name) - ?)) FROM asset_tags at6 "
                "JOIN tags t6 ON t6.tag_id=at6.tag_id "
                "WHERE at6.asset_id = a.asset_id AND t6.name LIKE ? "
                "ESCAPE '\\'), 999), 0) END")
            demote_params += [e, len(tt), like_escape(tt) + "%"]
        demote_sql = "(" + " * ".join(parts) + ") * "
    # R21 P1-8: over-fetch under --diverse so the fold cannot under-fill
    # (limit 3 of six near-dupes used to return 2). R22 N2: the window
    # covers the offset too — fold-then-slice over the fetched range
    fetch_limit = (offset + limit) * 3 if diverse else limit

    page: list[dict] = []
    if group_parts or fts_conds or like_parts:
        # Two assemblies:
        #  A) bare Latin probes only — the proven join + outer-MATCH + bm25
        #     fast path (unchanged shape, + hero multiplier under preset).
        #  B) any OR-group present — membership via per-term groups; score
        #     = correlated bm25 subqueries (assets_fts + desc bigram, R13
        #     §2.3), NULL only when neither index matched; the LIKE-only
        #     tier then ranks by _rank_score (idf x field evidence)
        #     instead of asset_id.
        use_b = bool(group_parts)
        if use_b:
            all_exprs = fts_conds + [e for _, _, e in group_parts if e]
            conds_sql = ([s for s, _, _ in group_parts]
                         + [s for s, _ in like_parts] + conds)
            q_params = ([p for _, ps, _ in group_parts for p in ps]
                        + [p for _, ps in like_parts for p in ps])
            score_parts: list[str] = []
            score_params: list = []
            if all_exprs:
                score_parts.append(
                    f"COALESCE((SELECT {BM25} FROM assets_fts "
                    f"WHERE assets_fts.rowid=a.asset_id "
                    f"AND assets_fts MATCH ?), 0)")
                score_params.append(" AND ".join(all_exprs))
            if desc_phrases:
                score_parts.append(
                    f"COALESCE((SELECT {BM25_DESC} FROM assets_desc_fts "
                    f"WHERE assets_desc_fts.rowid=a.asset_id "
                    f"AND assets_desc_fts MATCH ?), 0)")
                score_params.append(" OR ".join(desc_phrases))
            if score_parts:
                # NULLIF: a real bm25 match is strictly negative, so 0
                # means "neither index matched" -> LIKE-only tier (NULL)
                score_sql = (f"{hero_mult}{demote_sql}"
                             f"NULLIF({' + '.join(score_parts)}, 0) AS score")
            else:
                score_sql = "NULL AS score"
            rank_sql, rank_params = _rank_score(conn, all_terms, hero_preset) \
                if all_terms else ("", [])
            order_sql = f" ORDER BY {hero_tier}(score IS NULL)"
            if rank_sql:
                order_sql += (f", CASE WHEN score IS NULL THEN ({rank_sql}) "
                              f"END DESC")
            order_sql += ", score, a.asset_id"
            where_sql = " WHERE " + " AND ".join(conds_sql)
            sql = (
                f"SELECT a.asset_id, {score_sql} FROM assets a{where_sql}"
                f"{order_sql} LIMIT ? OFFSET ?"
            )
            for r in conn.execute(sql, demote_params + score_params
                                  + q_params + params + rank_params
                                  + [fetch_limit, 0 if diverse else offset]):
                page.append({"asset_id": r["asset_id"], "score": r["score"], "snippet": ""})
            if rank_sql:
                # R18-6: the evidence table served its ORDER BY — drop it
                conn.execute("DROP TABLE IF EXISTS _rank_ev")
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
            score_sql = (f"{hero_mult}{demote_sql}{BM25} AS score"
                         if fts_conds else "NULL AS score")
            order_sql = (f" ORDER BY {hero_tier}score, a.asset_id"
                         if fts_conds else f" ORDER BY {hero_tier}a.asset_id")
            sql = (
                f"SELECT a.asset_id, {score_sql} FROM assets a{join_sql}"
                f"{where_sql}{order_sql} LIMIT ? OFFSET ?"
            )
            for r in conn.execute(sql, demote_params + q_params + params
                                  + [fetch_limit, 0 if diverse else offset]):
                page.append({"asset_id": r["asset_id"], "score": r["score"], "snippet": ""})
    else:
        where_sql = (" WHERE " + " AND ".join(conds)) if conds else ""
        sql = (
            f"SELECT a.asset_id, NULL AS score FROM assets a{where_sql}"
            f" ORDER BY {hero_tier}a.asset_id LIMIT ? OFFSET ?"
        )
        for r in conn.execute(sql, params + [fetch_limit, 0 if diverse else offset]):
            page.append({"asset_id": r["asset_id"], "score": None, "snippet": ""})

    ids = [p["asset_id"] for p in page]

    # snippets for the final page only, from texts.body (P2-15)
    bodies: dict = {}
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
        # R21 P1-2: rights + meta ride the row — `--publishable` used to
        # drop 63.5% of a real corpus with no rights row while the row
        # itself showed no license (null = no rights row, not "checked")
        hero_col = (f", ({_hero_curated_sql()}) AS hero_curated"
                    if hero_preset else "")
        asset_rows = {
            r["asset_id"]: dict(r)
            for r in conn.execute(
                f"""SELECT a.asset_id, a.sha256, a.bytes, a.ext, a.category, a.kind, a.subtype,
                           a.topic, a.project, a.status, a.lifecycle, a.rating,
                           a.width, a.height, a.duration_ms,
                           (SELECT r.license FROM rights r WHERE r.asset_id=a.asset_id) AS license,
                           (SELECT r.publishable FROM rights r WHERE r.asset_id=a.asset_id) AS publishable,
                           (SELECT r.attribution_required FROM rights r WHERE r.asset_id=a.asset_id) AS attribution_required,
                           json_extract(a.meta, '$.era') AS era,
                           json_extract(a.meta, '$.medium') AS medium,
                           ({_CURATED_COND}) AS curated{hero_col},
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
            # agent feedback (round 2, item 6): `name` = basename — agents
            # printed r['name'] and got None on every row
            row["name"] = os.path.basename(row.get("path") or "")
            row["score"] = p["score"]
            row["snippet"] = p["snippet"]
            out.append(row)
    if diverse and out:
        # R18 P1 + R21 P1-8 + R22 N2: --diverse — near-dup rows fold out
        # in rank order (dHash, provenance, relations; tag+stem only with
        # --diverse-stem); the over-fetched window is sliced back to
        # [offset, offset+limit) so paginated pages stay stable
        out = _fold_diverse(conn, out, diverse_threshold,
                            stem=diverse_stem)[offset:offset + limit]
    if out and all_terms:
        _attach_why(conn, out, all_terms, bodies,
                    {t: expand_terms(conn, t) for t in all_terms} if expand else None)
    # R21 P1-9: the demoted rows say so — a row whose only match for some
    # term came through the prefix wildcard (not the whole word) is
    # marked why:substring (the score already carries the 0.5 factor)
    if subdrop and out and not exact:
        exact_sets = [{r[0] for r in conn.execute(
            "SELECT rowid FROM assets_fts WHERE assets_fts MATCH ?", (ex,))}
            for _, ex in subdrop]
        for row in out:
            if not all(row["asset_id"] in s for s in exact_sets):
                row.setdefault("why", []).append("substring")
    # R21 P2-1: under a media/hero preset, hero-kind rows without the
    # curation signal are marked (they rank below curated heroes anyway)
    if hero_preset:
        for row in out:
            if (row.get("kind") in HERO_KINDS and not row.get("hero_curated")
                    and "uncurated" not in (row.get("why") or [])):
                row.setdefault("why", []).append("uncurated")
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
    # P0 read hook: journaled ONLY when a session is already active — a
    # bare get/preview with no session records nothing (no implicit open,
    # no noise). record_event never commits; the read branch does.
    sess = session_mod.resolve(conn)
    if sess is not None:
        session_mod.record_event(conn, "read", "get", asset_id=asset_id,
                                 session=sess, detail={"ref": str(ref)})
        conn.commit()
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