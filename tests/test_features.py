"""Feature tests for the roadmap additions (①–④):

① tag alias/parent management entries (CLI + MCP)
② dHash near-duplicate report (report-only)
③ export CSV/JSONL/BibTeX + import-sidecars read-back
④ annotate --text-file (SLM backfill)

The env fixture supplies the standard corpus (root 'corpus', work 'book').
"""

from __future__ import annotations

import json
import os
import random

from PIL import Image

from asset_engine import cli as cli_mod
from asset_engine import db as dbmod
from asset_engine import mcp as mcp_mod
from asset_engine import near as near_mod
from asset_engine import scan as scan_mod
from asset_engine import search as search_mod
from asset_engine import sidecars as sidecars_mod


def _db(env):
    return str(env.tmp_path / "assets.db")


def _rpc(conn, tool, arguments, msg_id=1):
    resp = mcp_mod.handle_message(conn, {
        "jsonrpc": "2.0", "id": msg_id, "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    })
    result = resp["result"]
    if result.get("isError"):
        raise AssertionError(result["content"][0]["text"])
    return json.loads(result["content"][0]["text"])


# ------------------------------------------------- ① tag alias/parent entries

def test_tag_alias_cli(env, capsys):
    conn, dbpath = env.conn, _db(env)
    aid = env.asset_at("draft_v1.md")
    dbmod.add_tag(conn, aid, "geometry")
    conn.commit()

    assert cli_mod.main(["tag", "alias", "add", "geo", "geometry", "--json",
                         "--db", dbpath]) == 0
    capsys.readouterr()
    assert dbmod.resolve_tag_ids(conn, "geo") == dbmod.resolve_tag_ids(conn, "geometry")
    assert [r["alias_norm"] for r in dbmod.list_tag_aliases(conn)] == ["geo"]

    # remove by alias: the asset link goes, the alias row stays
    assert dbmod.remove_tag(conn, aid, "geo") == 1
    assert dbmod.list_tag_aliases(conn)

    # unknown target -> exit 2
    assert cli_mod.main(["tag", "alias", "add", "nope", "no-such-tag", "--json",
                         "--db", dbpath]) == 2

    assert cli_mod.main(["tag", "alias", "list", "--json", "--db", dbpath]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["alias_norm"] for r in rows] == ["geo"]


def test_tag_parent_cli(env):
    conn, dbpath = env.conn, _db(env)
    aid = env.asset_at("draft_v1.md")
    dbmod.add_tag(conn, aid, "ellipse")
    dbmod.add_tag(conn, aid, "conic")
    conn.commit()

    assert cli_mod.main(["tag", "parent", "add", "ellipse", "conic", "--json",
                         "--db", dbpath]) == 0
    parents = dbmod.list_tag_parents(conn)
    assert len(parents) == 1
    assert parents[0]["child_name"] == "ellipse" and parents[0]["parent_name"] == "conic"

    # idempotent; own-parent rejected; remove works
    assert cli_mod.main(["tag", "parent", "add", "ellipse", "conic", "--json",
                         "--db", dbpath]) == 0
    assert len(dbmod.list_tag_parents(conn)) == 1
    assert cli_mod.main(["tag", "parent", "add", "ellipse", "ellipse", "--json",
                         "--db", dbpath]) == 2
    assert cli_mod.main(["tag", "parent", "remove", "ellipse", "conic", "--json",
                         "--db", dbpath]) == 0
    assert dbmod.list_tag_parents(conn) == []


def test_mcp_tag_tree_actions(env):
    conn = env.conn
    aid = env.asset_at("draft_v1.md")
    dbmod.add_tag(conn, aid, "geometry")
    dbmod.add_tag(conn, aid, "conic")
    conn.commit()

    r = _rpc(conn, "tag", {"action": "alias_add", "name": "geom", "target": "geometry"})
    assert r["target"] == "geometry" and isinstance(r["tag_id"], int)
    r = _rpc(conn, "tag", {"action": "parent_add", "name": "conic", "target": "geometry"})
    assert r == {"child": "conic", "parent": "geometry"}
    assert len(_rpc(conn, "tag", {"action": "alias_list"})) == 1
    assert len(_rpc(conn, "tag", {"action": "parent_list"})) == 1
    r = _rpc(conn, "tag", {"action": "alias_remove", "name": "geom"})
    assert r["removed"] == 1
    r = _rpc(conn, "tag", {"action": "parent_remove", "name": "conic", "target": "geometry"})
    assert r["removed"] == 1

    # own parent -> isError
    resp = mcp_mod.handle_message(conn, {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "tag", "arguments": {
            "action": "parent_add", "name": "geometry", "target": "geometry"}},
    })
    assert resp["result"]["isError"] is True


# ------------------------------------------------------- ② dHash near report

def _grad_image(path, tweak: bool = False, seed: int | None = None,
                pixels: list | None = None):
    if pixels is not None:
        data = pixels
    elif seed is not None:
        rnd = random.Random(seed)
        data = [rnd.randrange(256) for _ in range(64 * 64)]
    else:
        data = [(x * 4) % 256 for _ in range(64) for x in range(64)]
        if tweak:
            data[0] = 255  # one-pixel change -> dHash distance ~1
    im = Image.new("L", (64, 64))
    im.putdata(data)
    im.convert("RGB").save(path)


def test_near_duplicates(env, capsys):
    conn, dbpath = env.conn, _db(env)
    book = env.book
    # deterministic recipe (RNG created ONCE — a per-element Random(n)
    # comprehension yields a constant image):
    #   a    random base image
    #   a2   base + constant offset -> same dHash (order-preserving), different
    #        bytes -> different sha256 -> distinct assets in one exact group
    #        (a byte-identical copy would merge into ONE asset at scan time)
    #   b    base with the top-left 8x8 block flipped -> measured dHash 4
    #   c    independent noise -> distance ~24 from everything
    rnd1 = random.Random(1)
    base = [rnd1.randrange(201) for _ in range(64 * 64)]  # <=200: +8 never wraps
    _grad_image(book / "near_a.png", pixels=base)
    _grad_image(book / "near_a2.png", pixels=[v + 8 for v in base])
    r = random.Random(6)
    b = list(base)
    for y in range(8):
        for x in range(8):
            b[y * 64 + x] = r.randrange(256)
    _grad_image(book / "near_b.png", pixels=b)
    rnd7 = random.Random(7)
    _grad_image(book / "near_c.png",
                pixels=[rnd7.randrange(256) for _ in range(64 * 64)])
    scan_mod.scan(conn, roots=["corpus"])
    aid_a = env.asset_at("book/near_a.png")
    aid_a2 = env.asset_at("book/near_a2.png")
    aid_b = env.asset_at("book/near_b.png")
    aid_c = env.asset_at("book/near_c.png")
    assert aid_a != aid_a2  # different bytes -> distinct assets

    res = near_mod.near_duplicates(conn, threshold=5, limit=200)
    assert res["hashed"] >= 4
    # R5-5: identical hashes fold into exact groups (never C(n,2) pairs)
    grp = next((g for g in res["exact_groups"]
                if {m["asset_id"] for m in g["members"]} >= {aid_a, aid_a2}), None)
    assert grp is not None and grp["count"] >= 2
    # near pair across hashes: a is its group's representative (scan order),
    # so (a, b) is the reported pair
    pair_ids = {(min(p["a"], p["b"]), max(p["a"], p["b"])) for p in res["pairs"]}
    assert (min(aid_a, aid_b), max(aid_a, aid_b)) in pair_ids
    assert res["total_pairs"] >= len(res["pairs"])
    # C is noise; a2 never appears in a pair (it lives in the exact group)
    for p in res["pairs"]:
        assert aid_c not in (p["a"], p["b"])
        assert aid_a2 not in (p["a"], p["b"])

    # second call: hashes cached in meta, nothing re-hashed
    res2 = near_mod.near_duplicates(conn, threshold=5, limit=200)
    assert res2["hashed"] == 0 and res2["cached"] >= 4

    # CLI surface: same shape through --json
    assert cli_mod.main(["report", "duplicates", "--near", "--threshold", "5",
                         "--json", "--db", dbpath]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["total_pairs"] >= 1 and out["exact_group_assets"] >= 2


# -------------------------------------------- ③ export + import-sidecars

def test_export_formats(env, capsys):
    dbpath = _db(env)
    out = env.tmp_path / "export"
    n_assets = env.conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]

    assert cli_mod.main(["export", "--format", "jsonl", "--out", str(out / "a.jsonl"),
                         "--db", dbpath]) == 0
    lines = (out / "a.jsonl").read_text().strip().splitlines()
    assert len(lines) == n_assets
    row = json.loads(lines[0])
    assert "asset_id" in row and "path" in row and "tags" in row

    assert cli_mod.main(["export", "--format", "csv", "--out", str(out / "a.csv"),
                         "--db", dbpath]) == 0
    head = (out / "a.csv").read_text().splitlines()[0]
    assert head.startswith("asset_id,sha256,ext")

    # bibtex: the fixture's book work
    assert cli_mod.main(["export", "--format", "bibtex", "--out", str(out / "a.bib"),
                         "--db", dbpath]) == 0
    bib = (out / "a.bib").read_text()
    assert "@book{book," in bib and "title = {book}" in bib

    # root filter + limit (--json prints rows to stdout; the --out calls above
    # each printed a summary line, so drain first)
    capsys.readouterr()
    assert cli_mod.main(["export", "--format", "csv", "--json", "--root", "corpus",
                         "--limit", "3", "--db", dbpath]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 3


def test_import_sidecars_roundtrip(env, capsys):
    conn, dbpath = env.conn, _db(env)
    aid = env.asset_at("draft_v1.md")

    # export the mirrors, then hand-edit one sidecar (external tool)
    assert cli_mod.main(["export-sidecars", "--json", "--db", dbpath]) == 0
    capsys.readouterr()
    sc = env.root / ".ae" / "draft_v1.md.json"
    assert sc.exists()
    data = json.loads(sc.read_text())
    data["tags"].setdefault("tag", []).append("fromsidecar")
    sc.write_text(json.dumps(data))

    # dry run: counted, not applied
    res = sidecars_mod.import_sidecars(conn, dry_run=True)
    assert res["dry_run"] is True and res["applied"] >= 1
    names = {t["name"] for t in dbmod.tags_of(conn, aid)}
    assert "fromsidecar" not in names

    # real run: folds into the DB as a manual tag
    res = sidecars_mod.import_sidecars(conn)
    assert res["dry_run"] is False
    names = {t["name"] for t in dbmod.tags_of(conn, aid)}
    assert "fromsidecar" in names
    src = [t for t in dbmod.tags_of(conn, aid) if t["name"] == "fromsidecar"][0]
    assert src["source"] == "manual"

    # CLI surface + corrupt sidecar skipped
    sc2 = env.root / ".ae" / "corrupt.json"
    sc2.write_text("{not json")
    assert cli_mod.main(["import-sidecars", "--dry-run", "--json", "--db", dbpath]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["scanned"] >= 2 and res["skipped"] >= 1  # corrupt sidecar skipped


# ------------------------------------------------- ④ annotate --text-file

def test_annotate_text_file(env):
    conn, dbpath = env.conn, _db(env)
    aid = env.asset_at("draft_v1.md")
    tf = env.tmp_path / "backfill.md"
    tf.write_text("zebrafish quantum ledger\n", encoding="utf-8")

    assert cli_mod.main(["annotate", str(aid), "--text-file", str(tf), "--json",
                         "--db", dbpath]) == 0
    body = conn.execute("SELECT body FROM texts WHERE asset_id=?", (aid,)).fetchone()
    assert body["body"].startswith("zebrafish quantum")
    hits = search_mod.search(conn, query="zebrafish")
    assert {r["asset_id"] for r in hits} == {aid}

    # MCP text_file path
    tf2 = env.tmp_path / "backfill2.md"
    tf2.write_text("platypus archive note\n", encoding="utf-8")
    r = _rpc(conn, "annotate", {"ref": str(aid), "text_file": str(tf2)}, msg_id=3)
    assert r["asset_id"] == aid
    body = conn.execute("SELECT body FROM texts WHERE asset_id=?", (aid,)).fetchone()
    assert body["body"].startswith("platypus")

# ------------------------------------------- Round 9: deposit triage (D-1/2/3/5)

def _src_tree(env, name="src", salt=""):
    src = env.tmp_path / name
    (src / "kit").mkdir(parents=True)
    (src / "docs").mkdir()
    (src / "kit" / "gen.py").write_text("print('hi')\n" + salt)
    (src / "kit" / "README.md").write_text("# kit readme\n" + salt)
    (src / "docs" / "README.md").write_text("# plan\nbody text\n" + salt)
    (src / "empty.bin").write_bytes(b"")
    return src


def test_import_dry_run(env):
    """D-2: plan without touching disk or DB; per-file keep/drop fields."""
    from asset_engine import importer as imp
    src = _src_tree(env)
    n0 = env.conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    r = imp.import_paths(env.conn, [str(src)], root="corpus", recursive=True,
                         to="imports/triage", dry_run=True)
    assert r["dry_run"] is True and r["would_import"] == 3
    assert r["zero_byte_skipped"] == 1 and r["errors"] == []
    for it in r["items"]:
        assert it["status"] == "would_import" and it["dedupe"] is False
        assert it["sha256"] and it["kind"] and it["dest"].startswith(
            str(env.tmp_path / "corpus" / "imports" / "triage"))
        assert not os.path.exists(it["dest"])          # nothing placed
    assert env.conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == n0
    # real run afterwards places exactly what the plan said
    r2 = imp.import_paths(env.conn, [str(src)], root="corpus", recursive=True,
                          to="imports/triage")
    assert r2["imported"] == 3 and r2["already_present"] == 0


def test_import_dry_run_dedupe(env):
    """D-2 + dedupe: an already-present sha is reported, not re-placed."""
    from asset_engine import importer as imp
    src = _src_tree(env)
    imp.import_paths(env.conn, [str(src / "kit" / "gen.py")], root="corpus",
                     to="imports/triage")
    dup = env.tmp_path / "dup.py"
    dup.write_bytes((src / "kit" / "gen.py").read_bytes())
    r = imp.import_paths(env.conn, [str(dup)], root="corpus",
                         to="imports/triage", dry_run=True)
    assert r["would_import"] == 0 and r["already_present"] == 1
    it = r["items"][0]
    assert it["dedupe"] is True and it["status"] == "already_present"
    assert it["existing_path"].endswith("gen.py")


def test_import_keep_tree(env):
    """D-1: --recursive flattens by default (same-name collision -> -2);
    --keep-tree preserves structure, no collisions."""
    from asset_engine import importer as imp
    src_a = _src_tree(env, "srcA")
    src_b = _src_tree(env, "srcB", salt="# salt b\n")  # different shas
    flat = imp.import_paths(env.conn, [str(src_a)], root="corpus",
                            recursive=True, to="imports/flat")
    names = sorted(os.path.basename(i["dest"]) for i in flat["items"])
    assert "README-2.md" in names                     # the flattening pain
    kt = imp.import_paths(env.conn, [str(src_b)], root="corpus", recursive=True,
                          to="imports/kt", keep_tree=True)
    rels = sorted(os.path.relpath(i["dest"], str(env.tmp_path / "corpus" / "imports" / "kt")).replace(os.sep, "/")
                  for i in kt["items"])
    assert rels == ["docs/README.md", "kit/README.md", "kit/gen.py"]
    assert all("-2" not in os.path.basename(r) for r in rels)


def test_import_dropped_report(env, tmp_path):
    """D-5: --dropped merges the agent's drop list into --report."""
    src = _src_tree(env)
    dropf = tmp_path / "dropped.json"
    drops = [{"path": "out/ep1.mp4", "bytes": 123, "reason": "regenerable",
              "license": None}]
    dropf.write_text(json.dumps(drops))
    rep = tmp_path / "deposit.json"
    assert cli_mod.main(["import", str(src / "kit"), "--root", "corpus",
                         "--recursive", "--to", "imports/triage",
                         "--dropped", str(dropf),
                         "--report", str(rep), "--json",
                         "--db", _db(env)]) == 0
    payload = json.loads(rep.read_text())
    assert payload["dropped"] == drops
    assert payload["imported"] == 2


# ------------------------------------------- Round 10: discovery surface (D3/D4/D5 + OKF)

def test_facets(env):
    """D3/R12-5: browsable vocabulary — values + counts + sample id."""
    dbpath = _db(env)
    out = json.loads(_cli_json(env, ["facets", "--json"]))
    assert set(out) >= {"category", "kind", "topic", "project", "tag"}
    kinds = {r["value"]: r["n"] for r in out["kind"]}
    assert kinds.get("doc", 0) >= 1 and "sample_id" in out["kind"][0]
    out2 = json.loads(_cli_json(env, ["facets", "--field", "topic", "--json"]))
    # R18 P0-4: every --json payload carries the db identity
    assert set(out2) == {"topic", "db_path", "assets"}


def _cli_json(env, argv):
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert cli_mod.main([*argv, "--db", _db(env)]) == 0
    return buf.getvalue()


def test_sheet(env, tmp_path):
    """D4: contact sheet from refs — cells labelled, file written."""
    fig = env.asset_at("book/fig/fig01.png")
    out = tmp_path / "sheet.jpg"
    payload = json.loads(_cli_json(env, ["sheet", str(fig), str(fig),
                                         "--out", str(out), "--cols", "2", "--json"]))
    assert payload["cells"] == 2 and payload["cols"] == 2
    assert out.exists() and out.stat().st_size > 1000
    from PIL import Image
    with Image.open(out) as im:
        w, h = im.size
    # cols x (thumb + label) — R18: LABEL_H 40 -> 55 (third why/dims line)
    assert w == 2 * 256 and h == 256 + 55


def test_preview(env):
    payload = json.loads(_cli_json(env, ["preview", "book/fig/fig01.png", "--json"]))
    assert payload["asset_id"] == env.asset_at("book/fig/fig01.png")
    assert payload["path"].endswith("fig01.png")
    assert payload["width"] and payload["height"]


def test_checkout(env, tmp_path):
    """D5: take out with the rights trail — copy + credits + work part."""
    fig = env.asset_at("book/fig/fig01.png")
    wid = json.loads(_cli_json(env, ["works", "add", "co-project", "--kind", "project",
                                     "--json"]))["work_id"]
    outdir = tmp_path / "taken"
    credits = tmp_path / "CREDITS.md"
    payload = json.loads(_cli_json(env, [
        "checkout", str(fig), "--to", str(outdir), "--credits", str(credits),
        "--work", str(wid), "--json"]))
    assert payload["checkout"] == 1 and payload["errors"] == []
    item = payload["items"][0]
    assert os.path.exists(item["dest"])
    assert not os.path.samefile(item["dest"], item["src"])  # copy, not hardlink
    text = credits.read_text()
    assert "| file | title | license |" in text
    assert item["sha256"][:12] in text
    wp = env.conn.execute(
        "SELECT role FROM work_parts WHERE work_id=? AND asset_id=?", (wid, fig)
    ).fetchone()
    assert wp and wp["role"] == "reference"


def test_okf_roundtrip(env, tmp_path):
    """G.4: export mirror (per-asset .md + index.md) -> adopt read-back."""
    bundle = tmp_path / "okf"
    out = json.loads(_cli_json(env, ["export-okf", "--root", "corpus",
                                     "--out", str(bundle), "--json"]))
    assert out["written"] >= 1
    assert (bundle / "index.md").exists()
    mds = [p for p in bundle.iterdir() if p.name.endswith(".md") and p.name != "index.md"]
    assert len(mds) == out["written"]
    # hand-written concept: description -> texts.body (fig01 has no body), tags
    fig = env.asset_at("book/fig/fig01.png")
    manual = tmp_path / "manual"
    manual.mkdir()
    (manual / "c1.md").write_text(
        "---\ntype: Asset\ntitle: fig01\ndescription: 玫瑰窗图解 resource placeholder\n"
        "tags: [rose-window, diagram]\nresource: book/fig/fig01.png\nstatus: stable\n---\n\n"
        "body ignored\n", encoding="utf-8")
    r = json.loads(_cli_json(env, ["adopt-okf", str(manual), "--json"]))
    assert r["descriptions_written"] == 1 and r["tags_added"] >= 2
    body = env.conn.execute("SELECT body FROM texts WHERE asset_id=?", (fig,)).fetchone()
    assert body and "玫瑰窗图解" in body["body"]
    hits = search_mod.search(env.conn, query="玫瑰窗图解", limit=10)
    assert any(h["asset_id"] == fig for h in hits)
    # idempotent: same file again -> skipped (meta.okf sha unchanged)
    r2 = json.loads(_cli_json(env, ["adopt-okf", str(manual), "--json"]))
    assert r2["descriptions_written"] == 0 and r2["skipped"] >= 1


def test_search_table_basename_tags(env):
    """R13-2: table shows basename + tags(+N), not the left-truncated path."""
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert cli_mod.main(["search", "--kind", "doc", "--db", _db(env)]) == 0
    out = buf.getvalue()
    assert "ch01.md" in out            # basename, not "…book/ch01.md" left-truncated
    assert "name" in out.splitlines()[0]  # the column is `name`, not `path`
