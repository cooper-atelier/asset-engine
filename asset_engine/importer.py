"""``ae import`` — the deposit surface: place files under a root, ingest.

The agent workflow counterpart of search/get: a project produces assets; the
user reviews the project's asset report; then the agent runs ``ae import``
to place the new files into the engine's corpus.

Per file:
1. sha256 — dedupe first: an existing asset with a live location means the
   file is already in the corpus → reported ``already_present`` with its
   existing path (nothing placed twice, nothing mis-shelved). Deposit
   metadata (facets/tags/work/rights) is applied to present files too (N2 —
   the report never claims writes that didn't happen), and ``--link move``
   relocates the source file into the corpus instead of no-opping (N10).
2. Destination: ``--to`` (root-relative, containment-checked against the
   root — N1) > the work's ``dir`` when it sits under the root >
   ``<root>/imports/<work-title-slug>``. Name collisions get a ``-2``/``-3``
   suffix. The destination is checked against the root's ``.aeignore`` (N9 —
   a deposit into a scanner-skipped dir would be half-tracked); ``--force``
   overrides.
3. Placement: ``hardlink`` (default — matches the engine's hardlink identity
   contract; **in-place edits to the source file rewrite the corpus copy**
   and supersede on the next rescan — use ``copy`` for artifacts you will
   edit; falls back to copy when cross-device) | ``copy`` | ``move``.
4. Ingest: the regular scan pipeline (``scan._process_file``) — scan_state,
   extract (texts.body), classify (NULL-fill), FTS.
5. Metadata: facet overrides (``--topic``/``--project`` — explicit beats
   classify), manual tags, work part (``--role``, default ``asset`` — D-3),
   rights (``--license``/``--credit``), then FTS refresh.

``--report <path>`` writes the deposit record (items with src/dest/asset_id/
sha/status/work/tags) — the JSON the user reviews before/after depositing.
``--dropped <json>`` merges an agent-written list of deliberately dropped
files ({path, bytes, reason, license?, ...}) into the report (D-5: the user
reviews "what was left out" too).
Directories need ``--recursive`` — which FLATTENS by default; ``--keep-tree``
preserves the walked directory structure under the destination (D-1).
``--dry-run`` plans without touching disk or DB: per-file
{src, dest, kind, category, sha256, dedupe, status} (D-2) — run it first,
show the user the keep/drop plan, then import. Zero-byte files are skipped
(scan parity).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3

from . import adopt as adopt_mod
from . import db as dbmod
from . import session as session_mod
from . import formats
from . import rules as rules_mod
from . import scan as scan_mod
from . import search as search_mod
from .db import now_iso

SKIP_DIRS = scan_mod.SKIP_DIRS
SKIP_FILES = scan_mod.SKIP_FILES


def _slug(s: str) -> str:
    s = re.sub(r"[^\w\-]+", "-", s.strip().lower())
    return re.sub(r"^-+|-+$", "", s) or "loose"


def _resolve_root(conn: sqlite3.Connection, root: str | None):
    if root:
        r = conn.execute("SELECT * FROM roots WHERE name=?", (root,)).fetchone()
        if r is None:
            raise ValueError(f"unknown root: {root!r} (ae root list)")
        return dict(r)
    all_roots = [dict(r) for r in conn.execute("SELECT * FROM roots ORDER BY root_id")]
    if len(all_roots) == 1:
        return all_roots[0]
    raise ValueError(
        f"{len(all_roots)} roots registered — pass --root "
        f"({', '.join(r['name'] for r in all_roots)})"
    )


def _collect_files(paths, recursive: bool) -> list[tuple[str, str | None]]:
    """[(abspath, walked_base)] — walked_base is the directory argument the
    file came from (None for directly-named files), so --keep-tree can
    rebuild the relative structure."""
    out: list[tuple[str, str | None]] = []
    for p in paths:
        p = os.path.abspath(os.path.expanduser(p))
        if os.path.isfile(p):
            out.append((p, None))
        elif os.path.isdir(p) and recursive:
            for dirpath, dirnames, filenames in os.walk(p):
                dirnames[:] = sorted(
                    d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                )
                for fn in sorted(filenames):
                    if fn in SKIP_FILES:
                        continue
                    out.append((os.path.join(dirpath, fn), p))
        elif os.path.isdir(p):
            raise ValueError(f"{p} is a directory — pass --recursive")
        else:
            raise ValueError(f"no such file: {p}")
    return out


def _dry_kind(src: str) -> str | None:
    f = formats.get(os.path.splitext(src)[1].lower())
    return f.kind if f else None


def _dry_category(conn, root_name: str, relpath: str):
    """category preview for the dry-run plan. R9-2: dest-relative for
    would_import items; the existing live path (root-relative) for
    already_present — the preview must match the classification the file
    would actually get, not the source basename."""
    ext = os.path.splitext(relpath)[1].lower()
    return rules_mod.category_for(root_name, relpath, ext)


def _file_dest_dir(dest_dir: str, src: str, base: str | None, keep_tree: bool) -> str:
    """D-1: with --keep-tree, walked files keep their directory under the
    argument root (same-name files in different subdirs stop colliding);
    without it, everything lands flat in dest_dir."""
    if keep_tree and base is not None:
        sub = os.path.relpath(os.path.dirname(src), base)
        if sub != ".":
            return os.path.join(dest_dir, sub)
    return dest_dir


def _dest_dir(conn: sqlite3.Connection, root: dict, to: str | None,
              work_id: int | None) -> str:
    if to:
        # N1: --to is root-relative; normpath + containment so ``..`` or an
        # absolute path can't deposit outside the root.
        d = os.path.normpath(os.path.join(root["path"], to))
        rp = root["path"]
        if d != rp and not d.startswith(rp + os.sep):
            raise ValueError(f"--to escapes the root: {to!r} (must stay under {rp})")
        return d
    if work_id is not None:
        w = conn.execute("SELECT dir FROM works WHERE work_id=?", (work_id,)).fetchone()
        if w and w["dir"]:
            d = os.path.abspath(w["dir"])
            if d == root["path"] or d.startswith(root["path"] + os.sep):
                return d
    if work_id is not None:
        w = conn.execute("SELECT title FROM works WHERE work_id=?", (work_id,)).fetchone()
        title = w["title"] if w else "loose"
        return os.path.join(root["path"], "imports", _slug(title))
    return os.path.join(root["path"], "imports", "loose")


def _unique_dest(dest_dir: str, name: str, sha: str) -> str:
    dest = os.path.join(dest_dir, name)
    if not os.path.exists(dest):
        return dest
    stem, ext = os.path.splitext(name)
    i = 2
    while os.path.exists(dest):
        dest = os.path.join(dest_dir, f"{stem}-{i}{ext}")
        i += 1
    return dest


def _apply_deposit_meta(conn: sqlite3.Connection, asset_id: int, work_id: int | None,
                        role: str, tags: list[str] | None, topic: str | None,
                        project: str | None, license_: str | None,
                        credit: str | None) -> bool:
    """Facet overrides + manual tags + work part + rights. Returns whether
    anything was written (the caller refreshes FTS). Used for both new and
    already-present assets (N2)."""
    applied = False
    if topic is not None or project is not None:
        conn.execute(
            "UPDATE assets SET topic=COALESCE(?, topic), project=COALESCE(?, project) "
            "WHERE asset_id=?",
            (topic, project, asset_id),
        )
        applied = True
    for t in tags or []:
        dbmod.add_tag(conn, asset_id, t, source="manual")
        applied = True
    if work_id is not None:
        adopt_mod.work_part_add(conn, work_id, asset_id, role)
        applied = True
    if license_ is not None or credit is not None:
        conn.execute(
            """INSERT INTO rights(asset_id, license, credit) VALUES(?,?,?)
               ON CONFLICT(asset_id) DO UPDATE SET license=COALESCE(excluded.license, license),
                 credit=COALESCE(excluded.credit, credit)""",
            (asset_id, license_, credit),
        )
        applied = True
    return applied


def import_paths(conn: sqlite3.Connection, paths: list[str], root: str | None = None,
                 to: str | None = None, work_id: int | None = None,
                 role: str = "asset", tags: list[str] | None = None,
                 topic: str | None = None, project: str | None = None,
                 license_: str | None = None, credit: str | None = None,
                 link: str = "hardlink", report: str | None = None,
                 recursive: bool = False, force: bool = False,
                 keep_tree: bool = False, dry_run: bool = False,
                 dropped: list | None = None,
                 purpose: str | None = None,
                 session: str | None = None,
                 allow_closed: bool = False) -> dict:
    root_row = _resolve_root(conn, root)
    root_id = root_row["root_id"]
    root_name = root_row["name"]
    if work_id is not None:
        w = conn.execute("SELECT work_id FROM works WHERE work_id=?", (work_id,)).fetchone()
        if w is None:
            raise ValueError(f"no such work: {work_id}")
    if dropped is not None and not isinstance(dropped, list):
        raise ValueError("--dropped must be a JSON list")
    files = _collect_files(paths, recursive)
    summary = scan_mod.ScanSummary()
    roots_map = scan_mod._roots_map(conn)
    dest_dir = _dest_dir(conn, root_row, to, work_id)
    # N9: a deposit into a dir the scanner skips (.aeignore) would be
    # half-tracked — never rehashed, never extracted on rescan. Check every
    # ancestor of the destination; --force overrides.
    ignore = scan_mod.Ignore.from_file(
        os.path.join(root_row["path"], scan_mod.IGNORE_NAME)
    )
    rel_dir = os.path.relpath(dest_dir, root_row["path"]).replace(os.sep, "/")
    if rel_dir != "." and not force:
        parts = rel_dir.split("/")
        for i in range(1, len(parts) + 1):
            if ignore.ignored("/".join(parts[:i]), True):
                raise ValueError(
                    f"destination {'/'.join(parts[:i])!r} is ignored by .aeignore — "
                    f"pass --force or pick another --to/work dir"
                )
    items: list[dict] = []
    imported = already = zero = 0
    errors: list[dict] = []

    for src, base in files:
        try:
            st = os.stat(src)
        except OSError as e:
            errors.append({"src": src, "error": str(e)})
            continue
        if st.st_size == 0:
            zero += 1
            continue
        sha = scan_mod.sha256_file(src)
        fdir = _file_dest_dir(dest_dir, src, base, keep_tree)  # D-1

        # dedupe: sha already in the corpus with a live location
        arow = conn.execute(
            "SELECT asset_id FROM assets WHERE sha256=?", (sha,)
        ).fetchone()
        if arow is not None:
            aid = arow["asset_id"]
            nloc = conn.execute(
                "SELECT COUNT(*) FROM locations WHERE asset_id=?", (aid,)
            ).fetchone()[0]
            if nloc > 0:
                existing = dbmod.primary_path(conn, aid)
                status, dest = "already_present", None
                if link == "move":
                    cand = _unique_dest(fdir, os.path.basename(src), sha)
                    if dry_run:
                        # D-2: plan the relocation, don't perform it
                        status, dest = "would_relocate", cand
                    else:
                        # N10: relocate intent — move the source file in and
                        # give the existing asset the new location (scan
                        # pipeline), instead of silently no-opping.
                        os.makedirs(fdir, exist_ok=True)
                        if os.path.exists(cand) and os.path.samefile(src, cand):
                            status = "already_in_place"
                        else:
                            shutil.move(src, cand)
                            rrel = os.path.relpath(cand, root_row["path"]).replace(os.sep, "/")
                            scan_mod._process_file(
                                conn, root_row, root_name, rrel, cand,
                                os.stat(cand, follow_symlinks=False), False, False,
                                summary, roots_map,
                            )
                            dest, status = cand, "relocated"
                if dry_run:
                    already += 1
                    # R9-2: category from the existing live path (root-
                    # relative), not the source basename
                    cat_rel = (os.path.relpath(existing, root_row["path"])
                               if existing and existing.startswith(root_row["path"])
                               else os.path.basename(existing or src))
                    items.append({
                        "src": src, "dest": dest, "asset_id": aid,
                        "sha256": sha, "status": status, "dedupe": True,
                        "existing_path": existing,
                        "kind": _dry_kind(src),
                        "category": _dry_category(conn, root_name, cat_rel),
                        "work_id": work_id, "role": role if work_id else None,
                        "tags": list(tags or []),
                    })
                    continue
                # N2: deposit metadata applies to present files too — the
                # report must never claim writes that didn't happen.
                applied = _apply_deposit_meta(
                    conn, aid, work_id, role, tags, topic, project, license_, credit
                )
                if applied:
                    search_mod.refresh_fts(conn, [aid])
                already += 1
                items.append({
                    "src": src, "dest": dest, "asset_id": aid,
                    "sha256": sha, "status": status, "existing_path": existing,
                    "work_id": work_id, "role": role if work_id else None,
                    "tags": list(tags or []), "metadata_applied": applied,
                })
                continue

        dest = _unique_dest(fdir, os.path.basename(src), sha)
        if dry_run:
            # D-2: the plan — no disk, no DB. sha is hashed (dedupe needs
            # it) but nothing is placed or written.
            rrel = os.path.relpath(dest, root_row["path"]).replace(os.sep, "/")
            imported += 1
            items.append({
                "src": src, "dest": dest, "sha256": sha,
                "status": "would_import", "dedupe": False,
                "kind": _dry_kind(src),
                "category": rules_mod.category_for(root_name, rrel, os.path.splitext(src)[1].lower()),
                "work_id": work_id, "role": role if work_id else None,
                "tags": list(tags or []),
            })
            continue

        os.makedirs(fdir, exist_ok=True)
        if link == "hardlink":
            try:
                os.link(src, dest)
            except OSError:
                shutil.copy2(src, dest)  # cross-device / EPERM
        elif link == "move":
            shutil.move(src, dest)
        else:
            shutil.copy2(src, dest)

        rel = os.path.relpath(dest, root_row["path"]).replace(os.sep, "/")
        dst_st = os.stat(dest, follow_symlinks=False)
        scan_mod._process_file(conn, root_row, root_name, rel, dest, dst_st,
                               False, False, summary, roots_map)  # rehash, reextract
        # locate the fresh asset (sha is unique per file)
        r = conn.execute("SELECT asset_id FROM assets WHERE sha256=?", (sha,)).fetchone()
        asset_id = r["asset_id"]

        _apply_deposit_meta(conn, asset_id, work_id, role, tags, topic, project,
                            license_, credit)
        search_mod.refresh_fts(conn, [asset_id])
        imported += 1
        items.append({
            "src": src, "dest": dest, "asset_id": asset_id, "sha256": sha,
            "status": "imported", "work_id": work_id, "role": role if work_id else None,
            "tags": list(tags or []),
        })

    if dry_run:
        result = {
            "dry_run": True,
            "root": root_name,
            "dest_dir": dest_dir,
            "link": link,
            "keep_tree": keep_tree,
            "files": len(files),
            "would_import": imported,
            "already_present": already,
            "zero_byte_skipped": zero,
            "errors": errors,
            "items": items,
        }
        if dropped is not None:
            # R9-2: symmetric shape — both modes report dropped_count; the
            # list itself travels in --report
            result["dropped_count"] = len(dropped)
    else:
        # P0 deposit hook: imported/relocated items are journaled (one
        # event per asset, tags snapshot in detail); already_present is a
        # dedupe hit, not an acquisition. record_event never commits —
        # the commit below covers it.
        dep = [it for it in items
               if it.get("asset_id")
               and it.get("status") in ("imported", "relocated")]
        if dep:
            # R21 P0-2: --session pins the journal target (explicit >
            # AE_SESSION > newest open); parallel agents disambiguate
            sess = session_mod.resolve_or_open(conn, session,
                                               allow_closed=allow_closed)
            for it in dep:
                session_mod.record_event(
                    conn, "deposit", "import", asset_id=it["asset_id"],
                    session=sess, purpose_note=purpose,
                    detail={"dest": it.get("dest"), "src": it["src"],
                            "tags": session_mod.tag_snapshot(
                                conn, it["asset_id"])})
        conn.commit()
        result = {
            "root": root_name,
            "dest_dir": dest_dir,
            "link": link,
            "files": len(files),
            "imported": imported,
            "already_present": already,
            "zero_byte_skipped": zero,
            "superseded": summary.superseded,
            "errors": errors,
            "items": items,
        }
        if dropped is not None:
            result["dropped_count"] = len(dropped)
    if report:
        report = os.path.abspath(os.path.expanduser(report))
        os.makedirs(os.path.dirname(report) or ".", exist_ok=True)
        payload = {k: v for k, v in result.items() if k != "items"}
        payload["imported_at"] = now_iso()
        payload["items"] = items
        if dropped is not None:
            # D-5: the agent's "what was left out" list travels with the
            # report — the user reviews drops, not just deposits.
            payload["dropped"] = dropped
        with open(report, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
            f.write("\n")
        result["report"] = report
    return result

# ------------------------------------------------------------------ checkout (D5)

def checkout_paths(conn: sqlite3.Connection, refs: list[str], to: str,
                   credits: str | None = None, work_id: int | None = None,
                   role: str = "reference", link: str = "copy",
                   purpose: str | None = None, session: str | None = None,
                   require_rights: bool = False,
                   allow_closed: bool = False) -> dict:
    """The reverse of import: take assets OUT with their rights trail.

    Each ref resolves (asset_id/sha/path) -> primary location -> copy (or
    hardlink/move) into ``to``; ``--credits`` appends a Markdown row per
    checkout (file/title/license/credit/asset_id/sha256); ``--work`` records
    the consumption as a work part. Idempotent-ish: re-checkout of the same
    ref gets a ``-2`` name, never an overwrite.
    """
    to = os.path.abspath(os.path.expanduser(to))
    os.makedirs(to, exist_ok=True)
    if work_id is not None:
        w = conn.execute("SELECT work_id FROM works WHERE work_id=?", (work_id,)).fetchone()
        if w is None:
            raise ValueError(f"no such work: {work_id}")
    items: list[dict] = []
    errors: list[dict] = []
    warnings: list[str] = []
    from . import search as search_mod
    # R21 P1-3: the rights pre-check — 63.5% of a real corpus has no
    # rights row, and a blank license cell in CREDITS.md reads as
    # "checked" downstream. --require-rights refuses the whole checkout
    # BEFORE any file moves; otherwise each gap is named in warnings.
    if require_rights:
        missing = []
        for ref in refs:
            aid = search_mod.resolve_ref(conn, ref)
            r = (conn.execute(
                    "SELECT license FROM rights WHERE asset_id=?",
                    (aid,)).fetchone() if aid is not None else None)
            if r is None or r["license"] is None:
                missing.append(str(ref))
        if missing:
            raise ValueError(
                f"{len(missing)} ref(s) have no rights row (or a NULL "
                f"license) — --require-rights refuses: {', '.join(missing[:10])}"
                + (" …" if len(missing) > 10 else ""))
    for ref in refs:
        aid = search_mod.resolve_ref(conn, ref)
        if aid is None:
            errors.append({"ref": ref, "error": "unresolved ref"})
            continue
        row = conn.execute(
            "SELECT a.sha256, a.ext FROM assets a WHERE a.asset_id=?", (aid,)
        ).fetchone()
        path = dbmod.primary_path(conn, aid)
        if not path or not os.path.exists(path):
            errors.append({"ref": ref, "asset_id": aid, "error": "no live location"})
            continue
        rights = conn.execute(
            "SELECT license, credit FROM rights WHERE asset_id=?", (aid,)
        ).fetchone()
        if rights is None:
            warnings.append(
                f"asset {aid} ({os.path.basename(path)}) has no rights row "
                f"— credit left blank (ae report rights)")
        elif rights["license"] is None:
            warnings.append(
                f"asset {aid} ({os.path.basename(path)}) has a rights row "
                f"with license NULL — credit left blank")
        dest = _unique_dest(to, os.path.basename(path), row["sha256"])
        if link == "hardlink":
            try:
                os.link(path, dest)
            except OSError:
                shutil.copy2(path, dest)
        elif link == "move":
            shutil.move(path, dest)
        else:
            shutil.copy2(path, dest)
        items.append({
            "ref": ref, "asset_id": aid, "sha256": row["sha256"],
            "src": path, "dest": dest,
            "license": rights["license"] if rights else None,
            "credit": rights["credit"] if rights else None,
        })
        if work_id is not None:
            # R18 P2 (agent feedback ⑥): the consumption trail — the work
            # part note names the checkout (+ the R21 purpose), so
            # `works report --with-assets` shows what was used, where it
            # went, and for which slot
            note = f"used_for {now_iso()} -> {to}"
            if purpose:
                note += f" | {purpose}"
            adopt_mod.work_part_add(conn, work_id, aid, role, note=note)
    # P0 extract hook: one event per checked-out ref (the implicit open
    # rides the same transaction; the commit below covers it).
    if items:
        sess = session_mod.resolve_or_open(conn, session,
                                           allow_closed=allow_closed)
        for it in items:
            session_mod.record_event(
                conn, "extract", "checkout", asset_id=it["asset_id"],
                session=sess, purpose_note=purpose,
                detail={"to": to, "link": link,
                        "src": it["src"], "dest": it["dest"]})
    conn.commit()
    if credits and items:
        credits = os.path.abspath(os.path.expanduser(credits))
        os.makedirs(os.path.dirname(credits) or ".", exist_ok=True)
        new_file = not os.path.exists(credits)
        with open(credits, "a", encoding="utf-8") as f:
            if new_file:
                f.write("# Credits\n\n| file | title | license | credit | "
                        "asset_id | sha256 | checked_out |\n"
                        "|---|---|---|---|---|---|---|\n")
            for it in items:
                title = os.path.basename(it["dest"])
                f.write(
                    f"| {title} | {title} | {it['license'] or '⚠ no license recorded'} "
                    f"| {it['credit'] or ''} | {it['asset_id']} "
                    f"| {it['sha256'][:12]} | {now_iso()} |\n"
                )
    return {"to": to, "link": link, "checkout": len(items),
            "credits": credits if (credits and items) else None,
            "work_id": work_id, "role": role if work_id else None,
            "errors": errors, "warnings": warnings, "items": items}


def tag_bulk_file(conn: sqlite3.Connection, path: str) -> dict:
    """R21 P1-6: batch tag add from a jsonl file — one
    ``{ref|refs, tags, ns?}`` object per line. "95 photos need subject:*
    tags" was 95 `tag add` calls; this is one file, one commit. Shared
    by the CLI (`ae tag bulk --from-file`) and the MCP tag tool."""
    from . import search as search_mod  # deferred: search imports session
    items = []
    with open(os.path.abspath(os.path.expanduser(path)), encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except ValueError:
                raise ValueError(f"{path}:{i}: bad JSON line")
    added = 0
    errors: list[dict] = []
    for it in items:
        refs = it.get("refs") or ([it["ref"]] if it.get("ref") is not None else [])
        names = it.get("tags") or []
        for ref in refs:
            aid = search_mod.resolve_ref(conn, ref)
            if aid is None:
                errors.append({"ref": ref, "error": "unresolved ref"})
                continue
            # R22 N4: the real attachment delta — a repeated tag used
            # to count (added: 1, actually 0 new)
            before = conn.execute(
                "SELECT COUNT(*) FROM asset_tags WHERE asset_id=?",
                (aid,)).fetchone()[0]
            search_mod.edit_tags(conn, aid, "add", names,
                                 namespace=it.get("ns"))
            added += conn.execute(
                "SELECT COUNT(*) FROM asset_tags WHERE asset_id=?",
                (aid,)).fetchone()[0] - before
    conn.commit()
    return {"items": len(items), "added": added, "errors": errors}
