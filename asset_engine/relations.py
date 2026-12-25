"""Relation inference: generated-by, translation-of, version-of, part-of, ocr-hint.

All writes ``source='rule'``; manual wins (source priority manual > rule >
manifest > scan; an existing manual relation is never overwritten).
``duplicate-of`` is manual-only (exact dupes already merged by sha256 into
one asset with N locations; near-dupes via ``ae relate``).

Each rule returns ``{"relations": [(src, dst, type, note)], "tags": [(asset_id, tag)]}``;
``infer_relations`` writes them unless ``dry_run``.
"""

from __future__ import annotations

import os
import re
import sqlite3

from . import db as dbmod
from . import formats
from . import rules
from .model import SOURCE_RANK

RENDER_EXTS = formats.RENDER_EXTS  # C.2: single source (formats registry)
MEDIA_MARKERS = ("media/videos/", "partial_movie_files/")

# N5: the relation vocabulary. Rules and consumers only know these; a typo'd
# manual type would be invisible to every rule forever. ``ae relate --force``
# (or MCP ``force: true``) is the escape hatch.
RELATION_TYPES = frozenset({
    "generated-by", "version-of", "translation-of", "part-of",
    "duplicate-of", "variant-of", "source-of",
})
OCR_BASENAME_RE = re.compile(
    r"(?i)^(pg\d+|p\d+[_-]\d+fig\d*|scan\d*|ocr[_-]|screenshot|untitled)"
)


def _stem_key(stem: str) -> str:
    """Separator-folded lowercase stem key: ``fig-ascendant-3d`` ≙
    ``fig_ascendant_3d`` ≙ ``Fig Ascendant 3d`` (real corpora mix them)."""
    return re.sub(r"[-_.\s]+", "", stem.lower())


def _write_relation(conn, src, dst, rtype, source="rule", note=None,
                    validate: bool = True) -> bool:
    if validate and rtype not in RELATION_TYPES:
        raise ValueError(
            f"unknown relation type: {rtype!r} "
            f"(valid: {', '.join(sorted(RELATION_TYPES))}; --force to override)"
        )
    if src == dst:
        return False
    row = conn.execute(
        "SELECT source FROM relations WHERE src_id=? AND dst_id=? AND type=?",
        (src, dst, rtype),
    ).fetchone()
    if row is not None:
        if SOURCE_RANK.get(row["source"], 0) >= SOURCE_RANK.get(source, 0):
            return False
        conn.execute(
            """UPDATE relations SET source=?, note=COALESCE(?, note)
                WHERE src_id=? AND dst_id=? AND type=?""",
            (source, note, src, dst, rtype),
        )
        return True
    conn.execute(
        "INSERT INTO relations(src_id, dst_id, type, note, source) VALUES(?,?,?,?,?)",
        (src, dst, rtype, note, source),
    )
    return True


def _work_of(conn) -> dict[int, int]:
    work_of: dict[int, int] = {}
    for r in conn.execute("SELECT asset_id, work_id FROM work_parts ORDER BY work_id, rowid"):
        work_of.setdefault(r["asset_id"], r["work_id"])
    return work_of


# ------------------------------------------------------------------ rules

def _rule_generated_by(conn):
    ops = {"relations": [], "tags": []}
    py_by_work: dict = {}
    for r in conn.execute(
        """SELECT wp.work_id AS work_id, a.asset_id AS asset_id, a.ext AS ext, l.path AS path
             FROM work_parts wp JOIN assets a ON a.asset_id=wp.asset_id
             JOIN locations l ON l.asset_id=a.asset_id AND l.is_primary=1"""
    ):
        if r["ext"] != ".py":
            continue
        stem = _stem_key(os.path.splitext(os.path.basename(r["path"]))[0])
        py_by_work.setdefault(r["work_id"], {}).setdefault(stem, []).append(r["asset_id"])
    work_of = _work_of(conn)
    qmarks = ",".join("?" * len(RENDER_EXTS))
    for r in conn.execute(
        f"SELECT asset_id, ext FROM assets WHERE ext IN ({qmarks})", RENDER_EXTS
    ):
        asset_id = r["asset_id"]
        path = dbmod.primary_path(conn, asset_id)  # C.2: single source
        if not path:
            continue
        portable = path.replace(os.sep, "/")
        render_path = any(m in portable for m in MEDIA_MARKERS)
        # Stem candidates: filename first, then parent dir — manim
        # partial_movie_files/<Scene>/<hash>.mp4 carry the scene in the
        # directory, and media/videos/<Scene>/<res>/ adds a grandparent.
        stem_cands = [_stem_key(os.path.splitext(os.path.basename(path))[0])]
        parent = os.path.basename(os.path.dirname(path))
        if parent:
            stem_cands.append(_stem_key(parent))
        if "media/videos/" in portable:
            gp = os.path.basename(os.path.dirname(os.path.dirname(path)))
            if gp:
                stem_cands.append(_stem_key(gp))
        target = None
        work_id = work_of.get(asset_id)
        if work_id is not None:
            idx = py_by_work.get(work_id, {})
            for k in stem_cands:
                if k in idx:
                    target = idx[k][0]
                    break
        if target is not None:
            ops["relations"].append((asset_id, target, "generated-by", None))
            ops["tags"].append((asset_id, "role:render"))
        elif render_path:
            ops["tags"].append((asset_id, "role:render"))
    return ops


def _rule_translation_of(conn):
    ops = {"relations": [], "tags": []}
    orig_by: dict = {}
    for r in conn.execute(
        """SELECT wp.work_id AS work_id, a.asset_id AS asset_id, l.path AS path
             FROM work_parts wp JOIN assets a ON a.asset_id=wp.asset_id
             JOIN locations l ON l.asset_id=a.asset_id AND l.is_primary=1
            WHERE wp.role='original_md'"""
    ):
        stem = rules.strip_version_suffixes(
            os.path.splitext(os.path.basename(r["path"]))[0].lower()
        )
        orig_by.setdefault((r["work_id"], stem), []).append(r["asset_id"])
    work_of = _work_of(conn)
    cand: dict[int, tuple] = {}
    for r in conn.execute(
        """SELECT wp.work_id AS work_id, wp.asset_id AS asset_id, l.path AS path
             FROM work_parts wp JOIN locations l ON l.asset_id=wp.asset_id AND l.is_primary=1
            WHERE wp.role='translation'"""
    ):
        cand[r["asset_id"]] = (r["work_id"], r["path"])
    for r in conn.execute(
        """SELECT a.asset_id AS asset_id, l.path AS path
             FROM assets a JOIN locations l ON l.asset_id=a.asset_id AND l.is_primary=1"""
    ):
        path = r["path"]
        portable = path.replace(os.sep, "/")
        if any(f"/{z}/" in portable for z in ("zh", "中文", "_zh", "_中文")):
            cand.setdefault(r["asset_id"], (work_of.get(r["asset_id"]), path))
    for asset_id, (work_id, path) in cand.items():
        if work_id is None:
            continue
        stem = os.path.splitext(os.path.basename(path))[0].lower()
        stem = re.sub(r"(__zh|_zh|\.zh)$", "", stem)
        cands = orig_by.get((work_id, stem), [])
        if cands:
            ops["relations"].append((asset_id, cands[0], "translation-of", None))
    return ops


# Version chains only among text-ish roles; None = unroled (workless)
# assets still chain by directory + stem (root-level draft pairs).
VERSION_ROLES = {"original_md", "translation", "draft", None}


def _rule_version_of(conn):
    ops = {"relations": [], "tags": []}
    role_of: dict[int, str] = {}
    for r in conn.execute("SELECT asset_id, role FROM work_parts ORDER BY work_id, rowid"):
        role_of.setdefault(r["asset_id"], r["role"])
    work_of = _work_of(conn)
    groups: dict = {}
    for r in conn.execute(
        """SELECT a.asset_id, a.sha256, a.mtime_ns, l.path
             FROM assets a JOIN locations l ON l.asset_id=a.asset_id AND l.is_primary=1"""
    ):
        role = role_of.get(r["asset_id"])
        if role not in VERSION_ROLES:
            continue
        stem = rules.strip_version_suffixes(
            os.path.splitext(os.path.basename(r["path"]))[0].lower()
        )
        wid = work_of.get(r["asset_id"])
        dirkey = (wid, None) if wid is not None else ("dir", os.path.dirname(r["path"]))
        key = (dirkey, stem, role)
        groups.setdefault(key, []).append(dict(r))
    for members in groups.values():
        if len({m["sha256"] for m in members}) < 2:
            continue
        members.sort(key=lambda m: (m["mtime_ns"] or 0, m["asset_id"]))
        for older, newer in zip(members, members[1:]):
            ops["relations"].append((newer["asset_id"], older["asset_id"], "version-of", None))
        for m in members[:-1]:
            ops["tags"].append((m["asset_id"], "value:superseded-candidate"))
    return ops


def _rule_part_of(conn):
    ops = {"relations": [], "tags": []}
    for w in conn.execute("SELECT work_id FROM works WHERE status='active' ORDER BY work_id"):
        work_id = w["work_id"]
        parts = conn.execute(
            "SELECT asset_id, role FROM work_parts WHERE work_id=? ORDER BY rowid", (work_id,)
        ).fetchall()
        if not parts:
            continue
        rep = next((p["asset_id"] for p in parts if p["role"] == "source"), parts[0]["asset_id"])
        for p in parts:
            if p["role"] in ("original_md", "translation", "draft"):
                ops["relations"].append((p["asset_id"], rep, "part-of", None))
    return ops


def _rule_ocr_hint(conn):
    ops = {"relations": [], "tags": []}
    for r in conn.execute(
        """SELECT a.asset_id, l.path FROM assets a
             JOIN locations l ON l.asset_id=a.asset_id AND l.is_primary=1
            WHERE a.ext IN ('.png','.jpg','.jpeg')"""
    ):
        base = os.path.basename(r["path"]).lower()
        if OCR_BASENAME_RE.match(base):
            ops["tags"].append((r["asset_id"], "value:ocr-candidate"))
    return ops


RULE_FUNCS = {
    "generated-by": _rule_generated_by,
    "translation-of": _rule_translation_of,
    "version-of": _rule_version_of,
    "part-of": _rule_part_of,
    "ocr-hint": _rule_ocr_hint,
}


def infer_relations(conn: sqlite3.Connection, rule: str | None = None,
                    dry_run: bool = False) -> dict:
    names = [rule] if rule else list(RULE_FUNCS)
    for n in names:
        if n not in RULE_FUNCS:
            raise ValueError(f"unknown rule: {n} (have: {', '.join(RULE_FUNCS)})")
    result: dict = {"dry_run": dry_run, "rules": {}}
    for name in names:
        ops = RULE_FUNCS[name](conn)
        result["rules"][name] = {
            "relations": len(ops["relations"]),
            "tags": len(ops["tags"]),
        }
        if not dry_run:
            for src, dst, rtype, note in ops["relations"]:
                _write_relation(conn, src, dst, rtype, "rule", note)
            for asset_id, tagname in ops["tags"]:
                dbmod.add_tag(conn, asset_id, tagname, source="rule")
            if ops["tags"]:
                from . import search as search_mod

                # P0-6: tag writes must refresh the FTS tags_text mirror.
                search_mod.refresh_fts(conn, {aid for aid, _ in ops["tags"]})
        conn.commit()
    return result