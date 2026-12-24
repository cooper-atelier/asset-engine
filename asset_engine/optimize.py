"""Optimize layer: rule-proposed keep/demote decisions.

Case-keyed staging (openDAM pattern): ``optimize_runs``/``optimize_proposals``
keyed by run_id — "what to keep/demote" as a batch instance. A report run
evaluates rules over assets and INSERTs proposals (state='proposed'); an apply
run flips proposals (state='applied') through asset_tags / assets / relations
and optionally quarantines files (opt-in ``--quarantine-dir``; never deletes).

v1 rules: render-generated, render-orphan, version-supersede, ocr-noise,
generator-keep, unlocated-source (report-only). No MILP — decisions are
rule-proposed, agent-decided.

Quarantine (P1-10): render-generated, render-orphan and ocr-noise also emit
``action='quarantine'`` proposals alongside tag/lifecycle. Apply executes
them only with ``--quarantine-dir`` (every location of the asset moves —
hardlink twins included; nothing is ever deleted); without the flag they
stay ``proposed`` (counted ``deferred_quarantine``). Quarantine proposals
whose files are gone everywhere stay proposed (``skipped_gone``).
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3

from . import db as dbmod
from .db import now_iso

RENDER_EXTS = (".mp4", ".mov", ".gif", ".webm")

# Rules whose physical demotion is quarantine-able (P1-10).
QUARANTINABLE = {"render-generated", "render-orphan", "ocr-noise"}


def _primary_loc(conn, asset_id: int):
    r = conn.execute(
        "SELECT path FROM locations WHERE asset_id=? AND is_primary=1", (asset_id,)
    ).fetchone()
    if r is None:
        r = conn.execute(
            "SELECT path FROM locations WHERE asset_id=? ORDER BY location_id LIMIT 1",
            (asset_id,),
        ).fetchone()
    return r["path"] if r else None


def _insert_proposal(conn, run_id, asset_id, rule, action, payload) -> None:
    conn.execute(
        """INSERT INTO optimize_proposals(run_id, asset_id, rule, action, payload)
           VALUES(?,?,?,?,?)""",
        (run_id, asset_id, rule, action, json.dumps(payload, ensure_ascii=False)),
    )


# ------------------------------------------------------------------ rules
# each: (conn, run_id) -> (candidates [(asset_id, bytes)], extra dict)

def _rule_render_generated(conn, run_id):
    cands = []
    qmarks = ",".join("?" * len(RENDER_EXTS))
    for r in conn.execute(
        f"""SELECT a.asset_id, a.bytes FROM assets a
             WHERE a.ext IN ({qmarks})
               AND EXISTS (SELECT 1 FROM relations r2
                            WHERE r2.src_id=a.asset_id AND r2.type='generated-by')""",
        RENDER_EXTS,
    ):
        cands.append((r["asset_id"], r["bytes"]))
        _insert_proposal(conn, run_id, r["asset_id"], "render-generated", "tag",
                         {"tag": "role:render"})
        _insert_proposal(conn, run_id, r["asset_id"], "render-generated", "lifecycle",
                         {"lifecycle": "generated"})
        _insert_proposal(conn, run_id, r["asset_id"], "render-generated", "quarantine",
                         {"location_path": _primary_loc(conn, r["asset_id"])})
    return cands, {}


def _rule_render_orphan(conn, run_id):
    cands = []
    qmarks = ",".join("?" * len(RENDER_EXTS))
    for r in conn.execute(
        f"""SELECT a.asset_id, a.bytes FROM assets a
             JOIN locations l ON l.asset_id=a.asset_id AND l.is_primary=1
             WHERE a.ext IN ({qmarks})
               AND (l.path LIKE '%/media/videos/%' OR l.path LIKE '%partial_movie_files/%')
               AND NOT EXISTS (SELECT 1 FROM relations r2
                                WHERE r2.src_id=a.asset_id AND r2.type='generated-by')""",
        RENDER_EXTS,
    ):
        cands.append((r["asset_id"], r["bytes"]))
        _insert_proposal(conn, run_id, r["asset_id"], "render-orphan", "tag",
                         {"tag": "role:render", "note": "render-orphan: no generator found"})
        _insert_proposal(conn, run_id, r["asset_id"], "render-orphan", "lifecycle",
                         {"lifecycle": "generated", "note": "review"})
        _insert_proposal(conn, run_id, r["asset_id"], "render-orphan", "quarantine",
                         {"location_path": _primary_loc(conn, r["asset_id"])})
    return cands, {}


def _rule_version_supersede(conn, run_id):
    cands = []
    seen = set()
    for r in conn.execute(
        "SELECT DISTINCT dst_id AS asset_id FROM relations WHERE type='version-of'"
    ):
        aid = r["asset_id"]
        if aid in seen:
            continue
        seen.add(aid)
        row = conn.execute("SELECT bytes FROM assets WHERE asset_id=?", (aid,)).fetchone()
        cands.append((aid, row["bytes"] if row else 0))
        _insert_proposal(conn, run_id, aid, "version-supersede", "lifecycle",
                         {"lifecycle": "superseded"})
        _insert_proposal(conn, run_id, aid, "version-supersede", "tag",
                         {"tag": "value:superseded-candidate"})
    return cands, {}


def _rule_ocr_noise(conn, run_id):
    cands = []
    for r in conn.execute(
        """SELECT a.asset_id, a.bytes FROM assets a
            WHERE a.rating IS NULL
              AND EXISTS (SELECT 1 FROM asset_tags at1 JOIN tags t1 ON t1.tag_id=at1.tag_id
                           WHERE at1.asset_id=a.asset_id AND t1.norm='ocr-candidate')
              AND NOT EXISTS (SELECT 1 FROM asset_tags at2 JOIN tags t2 ON t2.tag_id=at2.tag_id
                               WHERE at2.asset_id=a.asset_id AND t2.norm='symbolized')"""
    ):
        cands.append((r["asset_id"], r["bytes"]))
        _insert_proposal(conn, run_id, r["asset_id"], "ocr-noise", "tag",
                         {"tag": "value:ocr-noise-candidate"})
        _insert_proposal(conn, run_id, r["asset_id"], "ocr-noise", "quarantine",
                        {"location_path": _primary_loc(conn, r["asset_id"])})
    return cands, {}


def _rule_generator_keep(conn, run_id):
    cands = []
    for r in conn.execute(
        """SELECT a.asset_id, a.bytes FROM assets a
            WHERE a.ext='.py'
              AND EXISTS (SELECT 1 FROM relations r2
                           WHERE r2.dst_id=a.asset_id AND r2.type='generated-by')"""
    ):
        cands.append((r["asset_id"], r["bytes"]))
        _insert_proposal(conn, run_id, r["asset_id"], "generator-keep", "tag",
                         {"tag": "role:generator"})
        _insert_proposal(conn, run_id, r["asset_id"], "generator-keep", "lifecycle",
                         {"lifecycle": "active"})
    return cands, {}


def _rule_unlocated_source(conn, run_id):
    """Report-only: works with no role='source' part (missing book; list.md checklist)."""
    works = []
    for r in conn.execute(
        """SELECT w.work_id, w.title, w.dir FROM works w
            WHERE w.status='active'
              AND NOT EXISTS (SELECT 1 FROM work_parts wp
                               WHERE wp.work_id=w.work_id AND wp.role='source')"""
    ):
        works.append({"work_id": r["work_id"], "title": r["title"], "dir": r["dir"]})
    return [], {"works_without_source": works}


RULE_FUNCS = {
    "render-generated": _rule_render_generated,
    "render-orphan": _rule_render_orphan,
    "version-supersede": _rule_version_supersede,
    "ocr-noise": _rule_ocr_noise,
    "generator-keep": _rule_generator_keep,
    "unlocated-source": _rule_unlocated_source,
}


# ------------------------------------------------------------------ report / apply

def optimize_report(conn: sqlite3.Connection, rules: list[str] | None = None) -> dict:
    names = list(rules) if rules else list(RULE_FUNCS)
    for n in names:
        if n not in RULE_FUNCS:
            raise ValueError(f"unknown rule: {n} (have: {', '.join(RULE_FUNCS)})")
    run_id = conn.execute(
        "INSERT INTO optimize_runs(kind, rules, started_at) VALUES('report',?,?)",
        (json.dumps(names), now_iso()),
    ).lastrowid
    by_rule: dict = {}
    total_cands = total_bytes = total_props = 0
    for name in names:
        cands, extra = RULE_FUNCS[name](conn, run_id)
        n_props = conn.execute(
            "SELECT COUNT(*) FROM optimize_proposals WHERE run_id=? AND rule=?",
            (run_id, name),
        ).fetchone()[0]
        by_rule[name] = {
            "count": len(cands),
            "bytes": sum(b for _, b in cands),
            "proposals": n_props,
            **extra,
        }
        total_cands += len(cands)
        total_bytes += sum(b for _, b in cands)
        total_props += n_props
    summary = {
        "by_rule": by_rule,
        "totals": {"candidates": total_cands, "bytes": total_bytes, "proposals": total_props},
    }
    conn.execute(
        "UPDATE optimize_runs SET finished_at=?, summary=? WHERE run_id=?",
        (now_iso(), json.dumps(summary, ensure_ascii=False), run_id),
    )
    conn.commit()
    return {"run_id": run_id, **summary}


def optimize_apply(conn: sqlite3.Connection, run_id: int, rules: list[str] | None = None,
                   actions: list[str] | None = None, quarantine_dir: str | None = None,
                   decided_by: str = "cli") -> dict:
    run = conn.execute(
        "SELECT * FROM optimize_runs WHERE run_id=?", (run_id,)
    ).fetchone()
    if run is None:
        raise ValueError(f"no such run: {run_id}")
    if run["kind"] != "report":
        raise ValueError(f"run {run_id} is kind={run['kind']!r}, expected 'report'")
    props = conn.execute(
        "SELECT * FROM optimize_proposals WHERE run_id=? AND state='proposed'", (run_id,)
    ).fetchall()
    if rules:
        props = [p for p in props if p["rule"] in rules]
    if actions:
        props = [p for p in props if p["action"] in actions]

    apply_run_id = conn.execute(
        "INSERT INTO optimize_runs(kind, rules, started_at) VALUES('apply',?,?)",
        (json.dumps({"source_run": run_id, "rules": rules, "actions": actions}), now_iso()),
    ).lastrowid
    by_action: dict = {}
    deferred = skipped_gone = 0
    touched: set[int] = set()
    for p in props:
        payload = json.loads(p["payload"])
        if p["action"] == "quarantine":
            if not quarantine_dir:
                deferred += 1  # stays 'proposed' until an apply passes a dir
                continue
            if not _quarantine(conn, p, payload, quarantine_dir):
                skipped_gone += 1  # no file anywhere on disk — stay proposed
                continue
        else:
            _apply_proposal(conn, p, payload, quarantine_dir)
        conn.execute(
            """UPDATE optimize_proposals SET state='applied', decided_by=?, decided_at=?
                WHERE proposal_id=?""",
            (decided_by, now_iso(), p["proposal_id"]),
        )
        by_action[p["action"]] = by_action.get(p["action"], 0) + 1
        if p["action"] in ("tag", "untag"):
            touched.add(p["asset_id"])
    if touched:
        from . import search as search_mod

        search_mod.refresh_fts(conn, touched)  # P0-6: tags_text mirror
    summary = {"source_run": run_id, "applied": len(props) - deferred - skipped_gone,
               "by_action": by_action, "deferred_quarantine": deferred,
               "skipped_gone": skipped_gone}
    conn.execute(
        "UPDATE optimize_runs SET finished_at=?, summary=? WHERE run_id=?",
        (now_iso(), json.dumps(summary, ensure_ascii=False), apply_run_id),
    )
    conn.commit()
    return {"run_id": run_id, "apply_run_id": apply_run_id, **summary}


def _apply_proposal(conn, p, payload: dict, quarantine_dir: str | None) -> None:
    action = p["action"]
    asset_id = p["asset_id"]
    if action == "tag":
        dbmod.add_tag(conn, asset_id, payload["tag"], source="rule", note=payload.get("note"))
    elif action == "untag":
        dbmod.remove_tag(conn, asset_id, payload["tag"])
    elif action == "rate":
        conn.execute(
            "UPDATE assets SET rating=?, rating_note=COALESCE(?, rating_note) WHERE asset_id=?",
            (payload["rating"], payload.get("note"), asset_id),
        )
    elif action == "lifecycle":
        conn.execute(
            "UPDATE assets SET lifecycle=? WHERE asset_id=?",
            (payload["lifecycle"], asset_id),
        )
    elif action == "relate":
        from . import relations as rel_mod
        from . import search as search_mod

        def _resolve(v):
            return v if isinstance(v, int) else search_mod.resolve_ref(conn, v)

        src_id, dst_id = _resolve(payload["src"]), _resolve(payload["dst"])
        if src_id and dst_id:
            rel_mod._write_relation(
                conn, src_id, dst_id, payload["type"], "rule", payload.get("note")
            )
    elif action == "quarantine":
        _quarantine(conn, p, payload, quarantine_dir)
    else:
        raise ValueError(f"unknown proposal action: {action}")


def _quarantine(conn, p, payload: dict, quarantine_dir: str | None) -> bool:
    """Move EVERY location of the asset into quarantine_dir/<root>/<relpath>
    (hardlink twins included — moving one would leave the asset sitting at
    its old path via the other). Never deletes. Returns False when no file
    exists anywhere, so the proposal stays 'proposed' (P2-20)."""
    if not quarantine_dir:
        raise ValueError("quarantine proposals need --quarantine-dir")
    asset_id = p["asset_id"]
    locs = conn.execute(
        "SELECT * FROM locations WHERE asset_id=? ORDER BY location_id", (asset_id,)
    ).fetchall()
    if not locs:
        raise ValueError(f"no location for asset {asset_id}")
    if not any(os.path.exists(row["path"]) for row in locs):
        return False
    for row in locs:
        root = (
            conn.execute("SELECT * FROM roots WHERE root_id=?", (row["root_id"],)).fetchone()
            if row["root_id"]
            else None
        )
        root_name = root["name"] if root else "unrooted"
        root_path = root["path"] if root else os.path.dirname(row["path"])
        rel = os.path.relpath(row["path"], root_path)
        dest = os.path.join(quarantine_dir, root_name, rel)
        if os.path.exists(row["path"]):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(row["path"], dest)
            conn.execute("DELETE FROM scan_state WHERE path=?", (row["path"],))
        conn.execute(
            "UPDATE locations SET path=?, note='quarantined' WHERE location_id=?",
            (dest, row["location_id"]),
        )
    conn.execute(
        "UPDATE assets SET lifecycle='quarantined' WHERE asset_id=?", (asset_id,)
    )
    return True