"""The write-entry → read-back matrix (REVIEW round 5, item 6).

Every mutating command is followed by a read through the query surfaces
(``search`` / ``get`` / ``export`` / ``report``) asserting the write is
visible. R5-1/R5-3/R5-4 were all "write path tested, read path untested" —
this matrix is the structural guard against the next one.

tag add/remove · alias add · parent add · rate · relate · annotate meta/
text-file · export csv --out --json · import · export-sidecars →
import-sidecars · optimize report/apply · db gc dry-run.
"""

from __future__ import annotations

import csv
import json

from asset_engine import cli as cli_mod
from asset_engine import search as search_mod


def _db(env) -> str:
    return str(env.tmp_path / "assets.db")


def test_write_readback_matrix(env, capsys):
    dbpath = _db(env)
    conn = env.conn
    fig = "book/fig/fig01.png"
    md = "book/ch01.md"
    n_assets = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]

    def run(*a):
        """One CLI call; returns parsed JSON when the output is JSON."""
        assert cli_mod.main([*a, "--db", dbpath]) == 0, a
        out = capsys.readouterr().out
        out = out.strip()
        return json.loads(out) if out[:1] in "{[" else out

    # ---- tag add -> search --tag --------------------------------------
    run("tag", "add", fig, "matrix-tag")
    assert len(run("search", "--tag", "matrix-tag", "--json")["rows"]) == 1

    # ---- tag remove -> gone -------------------------------------------
    run("tag", "remove", fig, "matrix-tag")
    gone = run("search", "--tag", "matrix-tag", "--json")
    # R18 P0-4: rows/hits as before, plus the db identity keys and the
    # identity hint line
    assert gone["rows"] == [] and gone["media_hits"] is None
    assert gone["hero_hits"] is None
    assert gone["db_path"] and gone["assets"] == n_assets

    # ---- alias add -> search --tag <alias> + --tag-not (R5-1) ----------
    run("tag", "add", fig, "style:gothic")
    run("tag", "alias", "add", "goth", "style:gothic")
    assert len(run("search", "--tag", "goth", "--json")["rows"]) == 1
    assert len(run("search", "--tag-not", "goth", "--json")["rows"]) == n_assets - 1

    # ---- tag add <alias> resolves, no tag fork (R5-2) ------------------
    run("tag", "add", md, "goth")
    tag_rows = run("tags", "--json")
    assert not any(t["name"] == "goth" for t in tag_rows)  # no forked tag
    assert len(run("search", "--tag", "style:gothic", "--json")["rows"]) == 2

    # ---- parent add -> parent list (child must be a real tag) -----------
    run("tag", "add", fig, "art")
    run("tag", "parent", "add", "art", "style:gothic")
    parents = run("tag", "parent", "list", "--json")
    assert any(p["child_name"] == "art" and p["parent_name"] == "style:gothic"
               for p in parents)

    # ---- rate -> get ----------------------------------------------------
    run("rate", fig, "4")
    assert run("get", fig, "--json")["rating"] == 4.0

    # ---- relate -> get relations ---------------------------------------
    run("relate", fig, md, "variant-of")
    assert run("get", fig, "--json")["relations"]

    # ---- annotate --meta -> get meta ------------------------------------
    run("annotate", fig, "--meta", json.dumps({"note": "matrix-note"}))
    assert "matrix-note" in json.dumps(run("get", fig, "--json"))

    # ---- annotate --text-file -> search body ----------------------------
    tf = env.tmp_path / "backfill.md"
    tf.write_text("matrix backfill token zzqqx\n", encoding="utf-8")
    run("annotate", md, "--text-file", str(tf))
    assert any(h["asset_id"] == env.asset_at(md) for h in
               run("search", "--query", "zzqqx", "--json")["rows"])

    # ---- export --out --json writes the file (R5-4) + single-ns tags ----
    out_csv = env.tmp_path / "exp.csv"
    summary = run("export", "--format", "csv", "--out", str(out_csv), "--json")
    assert out_csv.exists() and summary["rows"] == n_assets
    with open(out_csv, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    fig_row = next(r for r in rows if r["path"].endswith("fig01.png"))
    assert "style:gothic" in fig_row["tags"]          # R5-3: not style:style:
    assert "style:style:" not in fig_row["tags"]

    # ---- import -> search by tag ----------------------------------------
    new = env.tmp_path / "deposit.md"
    new.write_text("deposited matrix asset\n", encoding="utf-8")
    run("import", str(new), "--root", "corpus", "--tag", "matriximp")
    assert len(run("search", "--tag", "matriximp", "--json")["rows"]) == 1

    # ---- export-sidecars -> import-sidecars (additive) ------------------
    side = env.tmp_path / "side"
    run("export-sidecars", "--root", "corpus", "--out", str(side),
        "--only-tagged", "--json")
    run("import-sidecars", "--out", str(side), "--json")
    assert len(run("search", "--tag", "style:gothic", "--json")["rows"]) == 2

    # ---- optimize report -> apply -> lifecycle read back -----------------
    # (render-orphan: Scene.mp4 sits under media/videos/ with no generator
    # relation — render-generated would need infer-relations first)
    rep = run("optimize", "report", "--json")
    run_id = rep["run_id"]
    assert rep["by_rule"]["render-orphan"]["proposals"] >= 1
    run("optimize", "apply", str(run_id), "--rule", "render-orphan", "--yes")
    mp4 = "book/fig/media/videos/Scene/1080p60/Scene.mp4"
    assert run("get", mp4, "--json")["lifecycle"] == "generated"

    # ---- in-place edit -> superseded -> db gc dry-run --------------------
    old_aid = env.asset_at(fig)
    (env.root / fig).write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40)  # edited
    from asset_engine import scan as scan_mod
    scan_mod.scan(conn, roots=["corpus"])
    conn.commit()
    row = conn.execute("SELECT status, lifecycle FROM assets WHERE asset_id=?",
                       (old_aid,)).fetchone()
    assert (row["status"], row["lifecycle"]) == ("missing", "superseded")
    conn.execute("UPDATE assets SET last_seen='2020-01-01T00:00:00Z' "
                 "WHERE asset_id=?", (old_aid,))
    conn.commit()
    gc = run("db", "gc", "--days", "30", "--dry-run", "--json")
    assert gc["dry_run"] and old_aid in gc["asset_ids"]

    # ---- library-level spot check: search module agrees ------------------
    # (fig was edited in place above, so its gothic tag lives on the now
    # missing old asset — default search excludes it; ch01 is the survivor)
    hits = search_mod.search(conn, tags=["style:gothic"], limit=10)
    assert {h["asset_id"] for h in hits} == {env.asset_at(md)}