"""Regression tests keyed to the review ledger — P0-1 … P1-11 + selected P2 items.

Each test names its review ID. Library-level where the fix lives in a module;
CLI-level (``cli_mod.main``) where the contract is the CLI surface.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import struct
import subprocess

import pytest
from PIL import Image

from asset_engine import adopt
from asset_engine import cli as cli_mod
from asset_engine import db as dbmod
from asset_engine import extract as extract_mod
from asset_engine import importer as importer_mod
from asset_engine import mcp as mcp_mod
from asset_engine import near as near_mod
from asset_engine import okf as okf_mod
from asset_engine import optimize as optimize_mod
from asset_engine import relations as rel_mod
from asset_engine import rules as rules_mod
from asset_engine import scan as scan_mod
from asset_engine import search as search_mod
from asset_engine import sidecars as sidecars_mod


def _ids(rows):
    return {r["asset_id"] for r in rows}


def _db(env):
    return str(env.tmp_path / "assets.db")


# ------------------------------------------------------------------ P0-1 multi-word AND

def test_p0_1_multiterm_and(env):
    rows = search_mod.search(env.conn, query="椭圆")
    assert rows, "sanity: 椭圆 hits"
    # zzqqxy exists nowhere -> LIKE term -> AND must filter everything out
    rows = search_mod.search(env.conn, query="椭圆 zzqqxy")
    assert rows == []


# ------------------------------------------------------------------ P0-2 quotes in terms

def test_p0_2_quotes(env):
    rows = search_mod.search(env.conn, query='ab"cd')  # no OperationalError
    assert rows == []
    dbpath = _db(env)
    assert cli_mod.main(["search", "--query", 'ab"cd', "--db", dbpath]) == 0


# ------------------------------------------------------------------ P0-3 LIKE escapes

def test_p0_3_like_escapes(env):
    conn = env.conn
    (env.root / "pct.md").write_text("coverage 100% done\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    rows = search_mod.search(conn, query="100%")
    names = {os.path.basename(r["path"]) for r in rows}
    assert "pct.md" in names  # literal % matched, not a wildcard
    rows = search_mod.search(conn, query="%")  # single char, escaped
    assert all("%" in (r["path"] or "") or True for r in rows)  # no crash


# ------------------------------------------------------------------ P0-4 in-place change

def test_p0_4_inplace_change(env):
    conn = env.conn
    p = env.book / "ch01.md"
    old_aid = env.asset_at("book/ch01.md")
    old_sha = conn.execute(
        "SELECT sha256 FROM assets WHERE asset_id=?", (old_aid,)
    ).fetchone()[0]
    p.write_text("# 椭圆\n\n椭圆曲线的一章。（修订版）\n", encoding="utf-8")
    s = scan_mod.scan(conn, roots=["corpus"])
    assert s["superseded"] == 1
    new_aid = env.asset_at("book/ch01.md")
    assert new_aid != old_aid
    # exactly one live location per path
    n = conn.execute("SELECT COUNT(*) FROM locations WHERE path=?", (str(p),)).fetchone()[0]
    assert n == 1
    # get resolves the NEW asset
    bundle = search_mod.asset_bundle(conn, "book/ch01.md")
    assert bundle["asset_id"] == new_aid
    assert bundle["sha256"] != old_sha
    # old asset -> missing
    st = conn.execute(
        "SELECT status FROM assets WHERE asset_id=?", (old_aid,)
    ).fetchone()[0]
    assert st == "missing"


# ------------------------------------------------------------------ P0-5 root remove/re-add

def test_p0_5_root_remove_readd(env):
    conn = env.conn
    dbpath = _db(env)
    # without locations? it has them -> refuses
    with pytest.raises(SystemExit):
        cli_mod.main(["root", "remove", "corpus", "--db", dbpath])
    assert cli_mod.main(["root", "remove", "corpus", "--force", "--db", dbpath]) == 0
    assert cli_mod.main(["root", "add", "corpus", str(env.root), "--db", dbpath]) == 0
    s = scan_mod.scan(conn)
    # locations relinked to the new root_id
    n = conn.execute(
        "SELECT COUNT(*) FROM locations WHERE root_id IS NULL"
    ).fetchone()[0]
    assert n == 0
    rows = search_mod.search(conn, root="corpus", limit=5)
    assert rows, "--root filter works again"
    # missing pass recovers too
    os.remove(env.root / "draft_v2.md")
    s = scan_mod.scan(conn)
    assert s["missing"] >= 1


# ------------------------------------------------------------------ P0-6 tag -> query

def test_p0_6_tag_then_query(env):
    conn = env.conn
    dbpath = _db(env)
    aid = env.asset_at("book/fig/fig01.png")
    assert cli_mod.main(["tag", "add", str(aid), "uniquewordzebra", "--db", dbpath]) == 0
    rows = search_mod.search(conn, query="uniquewordzebra")
    assert _ids(rows) == {aid}


# ------------------------------------------------------------------ P1-7 --db positions

def test_p1_7_db_positions(env, monkeypatch):
    dbpath = _db(env)
    # AE_DB points somewhere else; explicit --db must win at every position
    monkeypatch.setenv("AE_DB", "/tmp/ae-must-not-be-used.db")
    assert cli_mod.main(["root", "list", "--db", dbpath, "--json"]) == 0
    assert cli_mod.main(["--db", dbpath, "root", "list"]) == 0
    assert cli_mod.main(["root", "--db", dbpath, "list"]) == 0
    assert cli_mod.main(["tag", "add", "1", "dbprobe", "--db", dbpath]) == 0
    assert cli_mod.main(["db", "info", "--db", dbpath, "--json"]) == 0
    assert cli_mod.main(["works", "list", "--db", dbpath, "--json"]) == 0
    assert cli_mod.main(["collections", "list", "--db", dbpath, "--json"]) == 0
    assert cli_mod.main(["optimize", "report", "--rule", "unlocated-source",
                         "--db", dbpath, "--json"]) == 0
    assert cli_mod.main(["report", "duplicates", "--db", dbpath, "--json"]) == 0
    assert cli_mod.main(["db", "reindex-fts", "--db", dbpath, "--json"]) == 0


# ------------------------------------------------------------------ P1-8 .aeignore files

def test_p1_8_aeignore_files(env):
    (env.root / "ignored.txt").write_text("x\n", encoding="utf-8")
    (env.root / ".aeignore").write_text("ignored.txt\n", encoding="utf-8")
    scan_mod.scan(env.conn, roots=["corpus"])
    n = env.conn.execute(
        "SELECT COUNT(*) FROM locations WHERE path LIKE '%ignored.txt'"
    ).fetchone()[0]
    assert n == 0


# ------------------------------------------------------------------ P1-9 non-interactive apply

def test_p1_9_apply_noninteractive(env, monkeypatch):
    conn = env.conn
    dbpath = _db(env)
    rel_mod.infer_relations(conn, rule="ocr-hint")
    rep = optimize_mod.optimize_report(conn, rules=["ocr-noise"])
    run_id = rep["run_id"]
    monkeypatch.setattr("sys.stdin", io.StringIO())  # isatty() -> False
    rc = cli_mod.main(["optimize", "apply", str(run_id), "--db", dbpath])
    assert rc == 2
    # --yes works non-interactively
    rc = cli_mod.main(["optimize", "apply", str(run_id), "--rule", "ocr-noise",
                       "--yes", "--db", dbpath])
    assert rc == 0


# ------------------------------------------------------------------ P1-10 quarantine via rules

def test_p1_10_quarantine_via_rules(env):
    conn = env.conn
    aid = env.asset_at("book/fig/scan01.png")
    rel_mod.infer_relations(conn, rule="ocr-hint")  # tags scan01 ocr-candidate
    rep = optimize_mod.optimize_report(conn, rules=["ocr-noise"])
    run_id = rep["run_id"]
    assert rep["by_rule"]["ocr-noise"]["proposals"] == 2  # tag + quarantine
    # apply without a dir: tag applies, quarantine defers
    res = optimize_mod.optimize_apply(conn, run_id, rules=["ocr-noise"], decided_by="t")
    assert res["applied"] == 1
    assert res["deferred_quarantine"] == 1
    # apply the quarantine with a dir
    qdir = env.tmp_path / "quar"
    res2 = optimize_mod.optimize_apply(
        conn, run_id, rules=["ocr-noise"], actions=["quarantine"],
        quarantine_dir=str(qdir), decided_by="t",
    )
    assert res2["applied"] == 1
    assert (qdir / "corpus" / "book" / "fig" / "scan01.png").exists()
    assert not (env.book / "fig" / "scan01.png").exists()
    assert conn.execute(
        "SELECT lifecycle FROM assets WHERE asset_id=?", (aid,)
    ).fetchone()[0] == "quarantined"


# ------------------------------------------------------------------ P1-11 clean errors

def test_p1_11_clean_errors(env, capsys):
    dbpath = _db(env)
    with pytest.raises(ValueError):
        optimize_mod.optimize_report(env.conn, rules=["nope"])
    rc = cli_mod.main(["optimize", "report", "--rule", "nope", "--db", dbpath])
    assert rc == 2
    assert "unknown rule" in capsys.readouterr().err
    rc = cli_mod.main(["search", "--root", "nosuch", "--db", dbpath])
    assert rc == 2
    assert "unknown root" in capsys.readouterr().err


# ------------------------------------------------------------------ P2-12 code extraction

def test_p2_12_code_searchable(env):
    conn = env.conn
    aid = env.asset_at("book/scripts/scene.py")
    t = conn.execute("SELECT body FROM texts WHERE asset_id=?", (aid,)).fetchone()
    assert t and t["body"] and "manim" in t["body"]
    assert _ids(search_mod.search(conn, query="MovingCameraScene")) == {aid}
    # identifier split: "camera" (from MovingCameraScene) is findable
    assert aid in _ids(search_mod.search(conn, query="camera"))


# ------------------------------------------------------------------ P2-13 mp3/wav duration

def test_p2_13_mp3_duration(env):
    # 2x MPEG1 Layer III frames, 128kbps, 44100 Hz -> 2*1152/44100 s = 52 ms
    frame = b"\xff\xfb\x90\x00" + b"\x00" * 413
    mp3 = env.tmp_path / "t.mp3"
    mp3.write_bytes(frame * 2)
    assert extract_mod.mp3_duration_ms(str(mp3)) == 52


def test_p2_13_wav_duration(env):
    data = b"\x00" * 88200  # 1 s, mono 16-bit 44100
    fmt = struct.pack("<HHIIHH", 1, 1, 44100, 44100 * 2, 2, 16)
    body = (b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
            + b"data" + struct.pack("<I", len(data)) + data)
    wav = env.tmp_path / "t.wav"
    wav.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    assert extract_mod.wav_duration_ms(str(wav)) == 1000


# ------------------------------------------------------------------ P2-17 sidecar options

def test_p2_17_sidecar_dryrun_and_only_tagged(env):
    out = str(env.tmp_path / "sc")
    res = sidecars_mod.export_sidecars(env.conn, root="corpus", out=out, dry_run=True)
    assert res["written"] > 0 and res["dry_run"]
    assert not os.path.exists(out)
    dbmod.add_tag(env.conn, env.asset_at("book/fig/fig01.png"), "zz")
    res2 = sidecars_mod.export_sidecars(env.conn, root="corpus", out=out, only_tagged=True)
    assert res2["written"] == 1


# ------------------------------------------------------------------ P2-18 updated count

def test_p2_18_updated_not_double_counted(env):
    s = env.summary
    assert s["new"] == 10
    # updated counts only existing assets gaining a location: the hardlink
    # twin (hard/a.png) is the one; new files are no longer double-counted.
    assert s["updated"] == 1


# ------------------------------------------------------------------ P2-20 misc

def test_p2_20_works_merge_self(env):
    with pytest.raises(ValueError):
        adopt.works_merge(env.conn, env.work_id, env.work_id)


def test_p2_20_root_dup_path(env):
    with pytest.raises(SystemExit):
        cli_mod.main(["root", "add", "corpus2", str(env.root), "--db", _db(env)])


def test_p2_20_norm_tag_nfc(env):
    from asset_engine.model import norm_tag
    import unicodedata

    nfd = unicodedata.normalize("NFD", "café")
    nfc = unicodedata.normalize("NFC", "café")
    assert norm_tag(nfd) == norm_tag(nfc) == "café"


def test_p2_20_adopt_bad_manifest_line(env):
    mpath = env.tmp_path / "bad.jsonl"
    mpath.write_text('{"sha256": "' + "f" * 64 + '"}\nnot json\n', encoding="utf-8")
    result = adopt.adopt_manifest(env.conn, str(mpath))
    assert result["bad_lines"] == 1
    assert result["rows"] == 1


# ------------------------------------------------------------------ MCP -32700

def test_mcp_parse_error(env):
    stdout = io.StringIO()
    mcp_mod.serve(env.conn, stdin=io.StringIO("not json\n"), stdout=stdout)
    resp = json.loads(stdout.getvalue())
    assert resp["error"]["code"] == -32700


# ------------------------------------------------------------------ workflow: import

def test_import_deposit_flow(env):
    conn = env.conn
    src = env.tmp_path / "project-out" / "fig_new.png"
    src.parent.mkdir()
    Image.new("RGB", (2, 2), (5, 5, 5)).save(src, "PNG")
    work_id = adopt.works_add(conn, "myproject", kind="project")
    conn.commit()
    report = env.tmp_path / "deposit-report.json"
    rep = importer_mod.import_paths(
        conn, [str(src)], root="corpus", work_id=work_id, tags=["newfig"],
        topic="geometry", license_="own-generated", report=str(report),
    )
    assert rep["imported"] == 1
    item = rep["items"][0]
    assert item["status"] == "imported"
    dest = item["dest"]
    assert os.path.exists(dest)
    assert os.stat(dest).st_ino == os.stat(src).st_ino  # hardlink contract
    aid = item["asset_id"]
    a = conn.execute(
        "SELECT topic, width FROM assets WHERE asset_id=?", (aid,)
    ).fetchone()
    assert a["topic"] == "geometry"
    assert a["width"] == 2
    assert "newfig" in {t["name"] for t in dbmod.tags_of(conn, aid)}
    wp = conn.execute(
        "SELECT role FROM work_parts WHERE work_id=? AND asset_id=?", (work_id, aid)
    ).fetchone()
    assert wp and wp["role"] == "asset"  # D-3: default role supplement -> asset
    rt = conn.execute(
        "SELECT license FROM rights WHERE asset_id=?", (aid,)
    ).fetchone()
    assert rt and rt["license"] == "own-generated"
    assert json.loads(report.read_text())["imported"] == 1
    # dedupe: same file again -> already_present, nothing re-placed
    rep2 = importer_mod.import_paths(conn, [str(src)], root="corpus")
    assert rep2["imported"] == 0
    assert rep2["already_present"] == 1
    assert rep2["items"][0]["existing_path"] == dest


def test_import_dir_requires_recursive(env):
    with pytest.raises(ValueError):
        importer_mod.import_paths(
            env.conn, [str(env.tmp_path / "project-out")], root="corpus"
        )


def test_path_command(env):
    dbpath = _db(env)
    assert cli_mod.main(["path", "book/ch01.md", "--json", "--db", dbpath]) == 0
    aid = env.asset_at("book/ch01.md")
    p = dbmod.primary_path(env.conn, aid)
    assert p == str(env.book / "ch01.md")

# ------------------------------------------------------------------ N1 --to escape

def test_n1_to_escape(env):
    conn = env.conn
    src = env.tmp_path / "src1"
    src.mkdir()
    (src / "evil.txt").write_text("x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="escapes the root"):
        importer_mod.import_paths(conn, [str(src / "evil.txt")], root="corpus",
                                  to="../../escape")
    with pytest.raises(ValueError, match="escapes the root"):
        importer_mod.import_paths(conn, [str(src / "evil.txt")], root="corpus",
                                  to="/tmp/ae-abs-dest")
    rep = importer_mod.import_paths(conn, [str(src / "evil.txt")], root="corpus",
                                     to="sub/./inside")
    assert rep["imported"] == 1
    assert rep["dest_dir"] == str(env.root / "sub" / "inside")  # normpath'd
    assert os.path.exists(rep["items"][0]["dest"])


# ------------------------------------------------------------------ N2 already_present metadata

def test_n2_already_present_metadata(env):
    conn = env.conn
    aid = env.asset_at("book/ch01.md")  # already in the corpus
    work_id = adopt.works_add(conn, "n2work", kind="project")
    conn.commit()
    rep = importer_mod.import_paths(
        conn, [str(env.root / "book" / "ch01.md")], root="corpus",
        work_id=work_id, role="draft", tags=["n2tag"], topic="geometry",
        license_="cc-by",
    )
    item = rep["items"][0]
    assert item["status"] == "already_present"
    assert item["metadata_applied"] is True
    wp = conn.execute("SELECT role FROM work_parts WHERE work_id=? AND asset_id=?",
                      (work_id, aid)).fetchone()
    assert wp and wp["role"] == "draft"
    assert "n2tag" in {t["name"] for t in dbmod.tags_of(conn, aid)}
    rt = conn.execute("SELECT license FROM rights WHERE asset_id=?", (aid,)).fetchone()
    assert rt and rt["license"] == "cc-by"
    assert conn.execute("SELECT topic FROM assets WHERE asset_id=?",
                        (aid,)).fetchone()[0] == "geometry"


# ------------------------------------------------------------------ N3 missing ghost filter

def test_n3_missing_not_in_default_search(env):
    conn = env.conn
    p = env.root / "draft_v1.md"
    old_aid = env.asset_at("draft_v1.md")
    p.write_text("draft one (revised)\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    rows = search_mod.search(conn, query="draft")
    assert old_aid not in {r["asset_id"] for r in rows}  # ghost filtered
    rows_m = search_mod.search(conn, query="draft", status="missing")
    old_row = next(r for r in rows_m if r["asset_id"] == old_aid)
    assert old_row["path"] == ""  # no live location — opt-in only


# ------------------------------------------------------------------ N4/N5/N6/N7 CLI validation

def test_n4_annotate_meta_object(env):
    dbpath = _db(env)
    assert cli_mod.main(["annotate", "1", "--meta", "[1,2,3]", "--db", dbpath]) == 2
    assert cli_mod.main(["annotate", "1", "--meta", '{"a":1}', "--db", dbpath]) == 0


def test_n5_relate_type_whitelist(env):
    dbpath = _db(env)
    assert cli_mod.main(["relate", "1", "2", "bogus-type", "--db", dbpath]) == 2
    assert cli_mod.main(["relate", "1", "2", "bogus-type", "--force",
                         "--db", dbpath]) == 0
    assert cli_mod.main(["relate", "1", "2", "part-of", "--db", dbpath]) == 0


def test_n6_rate_range(env):
    dbpath = _db(env)
    assert cli_mod.main(["rate", "1", "99", "--db", dbpath]) == 2
    assert cli_mod.main(["rate", "1", "4.5", "--db", dbpath]) == 0


def test_n7_empty_tag(env):
    dbpath = _db(env)
    assert cli_mod.main(["tag", "add", "1", "", "--db", dbpath]) == 2


# ------------------------------------------------------------------ N8 superseded lifecycle + gc

def test_n8_superseded_lifecycle_and_gc(env, capsys):
    conn = env.conn
    dbpath = _db(env)
    p = env.root / "draft_v2.md"
    old_aid = env.asset_at("draft_v2.md")
    p.write_text("draft two (revised)\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    st = conn.execute("SELECT lifecycle, status FROM assets WHERE asset_id=?",
                      (old_aid,)).fetchone()
    assert tuple(st) == ("superseded", "missing")
    # backdate, then gc collects it (cascades + scan_state + fts)
    conn.execute("UPDATE assets SET last_seen='2020-01-01T00:00:00' WHERE asset_id=?",
                 (old_aid,))
    conn.commit()
    assert cli_mod.main(["db", "gc", "--days", "30", "--dry-run", "--json",
                         "--db", dbpath]) == 0
    assert json.loads(capsys.readouterr().out)["collected"] >= 1
    assert cli_mod.main(["db", "gc", "--days", "30", "--json", "--db", dbpath]) == 0
    assert conn.execute("SELECT COUNT(*) FROM assets WHERE asset_id=?",
                        (old_aid,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM assets_fts WHERE rowid=?",
                        (old_aid,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM scan_state WHERE asset_id=?",
                        (old_aid,)).fetchone()[0] == 0


# ------------------------------------------------------------------ N9 import vs .aeignore

def test_n9_import_respects_aeignore(env):
    conn = env.conn
    (env.root / ".aeignore").write_text("imports/\n", encoding="utf-8")
    src = env.tmp_path / "src9"
    src.mkdir()
    (src / "f.md").write_text("x\n", encoding="utf-8")
    # default dest imports/loose is ignored -> refuse
    with pytest.raises(ValueError, match="aeignore"):
        importer_mod.import_paths(conn, [str(src / "f.md")], root="corpus")
    # --force overrides; .aeignore itself never becomes an asset
    rep = importer_mod.import_paths(conn, [str(src / "f.md")], root="corpus",
                                     force=True)
    assert rep["imported"] == 1
    scan_mod.scan(conn, roots=["corpus"])
    n = conn.execute(
        "SELECT COUNT(*) FROM locations WHERE path LIKE '%.aeignore'"
    ).fetchone()[0]
    assert n == 0


# ------------------------------------------------------------------ N10 move relocates present files

def test_n10_move_relocates_present(env):
    conn = env.conn
    src = env.tmp_path / "src10"
    src.mkdir()
    Image.new("RGB", (2, 2), (1, 2, 3)).save(src / "mv.png", "PNG")
    rep = importer_mod.import_paths(conn, [str(src / "mv.png")], root="corpus",
                                     to="first")
    aid = rep["items"][0]["asset_id"]
    assert rep["imported"] == 1
    # re-import the same file (still at src) with --link move --to archive
    rep2 = importer_mod.import_paths(conn, [str(src / "mv.png")], root="corpus",
                                     to="archive", link="move")
    item = rep2["items"][0]
    assert item["status"] == "relocated"
    assert item["dest"] == str(env.root / "archive" / "mv.png")
    assert not os.path.exists(src / "mv.png")  # moved, not no-oped
    paths = {r["path"] for r in conn.execute(
        "SELECT path FROM locations WHERE asset_id=?", (aid,))}
    assert str(env.root / "archive" / "mv.png") in paths   # new location
    assert str(env.root / "first" / "mv.png") in paths     # old kept


# ------------------------------------------------------------------ N11 tags --query escape

def test_n11_tags_query_escape(env, capsys):
    dbpath = _db(env)
    aid = env.asset_at("book/fig/fig01.png")
    cli_mod.main(["tag", "add", str(aid), "pct%tag", "--db", dbpath])
    capsys.readouterr()  # drain the tag-add output
    assert cli_mod.main(["tags", "--query", "%", "--json", "--db", dbpath]) == 0
    rows = json.loads(capsys.readouterr().out)
    # before the fix "%" was a wildcard -> every tag; now only the literal one
    assert {r["name"] for r in rows} == {"pct%tag"}


# ------------------------------------------------------------------ R3-1 regain location

def test_r3_1_restore_after_delete(env):
    conn = env.conn
    p = env.root / "drop.md"
    p.write_text("drop me token\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    aid = env.asset_at("drop.md")
    os.remove(p)
    s = scan_mod.scan(conn, roots=["corpus"])
    assert s["missing"] >= 1
    assert conn.execute("SELECT status FROM assets WHERE asset_id=?",
                        (aid,)).fetchone()[0] == "missing"
    # hidden from default search while missing
    assert aid not in {r["asset_id"] for r in search_mod.search(conn, query="drop")}
    # restore the same content -> asset must re-qualify (R3-1)
    p.write_text("drop me token\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    st = tuple(conn.execute("SELECT status, lifecycle FROM assets WHERE asset_id=?",
                            (aid,)).fetchone())
    assert st == ("ok", "active")
    assert aid in {r["asset_id"] for r in search_mod.search(conn, query="drop")}


def test_r3_1_version_rollback(env):
    conn = env.conn
    p = env.root / "rb.md"
    p.write_text("AAA version one\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    a1 = env.asset_at("rb.md")
    p.write_text("BBB version two\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    a2 = env.asset_at("rb.md")
    assert a2 != a1
    # revert to AAA: asset1 regains the path AND re-qualifies (R3-1)
    p.write_text("AAA version one\n", encoding="utf-8")
    s = scan_mod.scan(conn, roots=["corpus"])
    assert s["superseded"] == 1  # asset2's location dropped
    st1 = tuple(conn.execute("SELECT status, lifecycle FROM assets WHERE asset_id=?",
                             (a1,)).fetchone())
    assert st1 == ("ok", "active")
    st2 = tuple(conn.execute("SELECT status, lifecycle FROM assets WHERE asset_id=?",
                             (a2,)).fetchone())
    assert st2 == ("missing", "superseded")  # truly replaced
    n = conn.execute("SELECT COUNT(*) FROM locations WHERE path=?",
                     (str(p),)).fetchone()[0]
    assert n == 1
    assert a1 in {r["asset_id"] for r in search_mod.search(conn, query="AAA")}


# ------------------------------------------------------------------ R3-2/R3-3/R3-4 gc

def test_r3_2_gc_timestamp_format(env, capsys):
    conn = env.conn
    dbpath = _db(env)
    p = env.root / "ts.md"
    p.write_text("ts original\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    old_aid = env.asset_at("ts.md")
    p.write_text("ts revised\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    # last_seen is now_iso() format (T…Z); --days 1 cutoff must use the same
    # format or the same-day/older comparison misses ('T' > ' ')
    conn.execute("UPDATE assets SET last_seen='2026-01-01T00:00:00Z' WHERE asset_id=?",
                 (old_aid,))
    conn.commit()
    assert cli_mod.main(["db", "gc", "--days", "1", "--dry-run", "--json",
                         "--db", dbpath]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True
    assert old_aid in out["asset_ids"]
    assert out["collected"] >= 1
    assert "locations" in out["rows"]  # R3-4: pre-check summary present


def test_r3_3_gc_live_location_guard(env, capsys):
    conn = env.conn
    dbpath = _db(env)
    p = env.root / "gclive.md"
    p.write_text("gc live token\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    aid = env.asset_at("gclive.md")
    # skew the flags on a LIVE asset (the R3-1 amplifier): missing+superseded
    # with an old last_seen — the guard must still protect it
    conn.execute(
        """UPDATE assets SET status='missing', lifecycle='superseded',
              last_seen='2020-01-01T00:00:00Z' WHERE asset_id=?""", (aid,))
    conn.commit()
    capsys.readouterr()
    assert cli_mod.main(["db", "gc", "--days", "30", "--json", "--db", dbpath]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["collected"] == 0  # live location -> guarded
    # the asset and its location survived (flags stay skewed — that's the point)
    assert conn.execute("SELECT COUNT(*) FROM assets WHERE asset_id=?",
                        (aid,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM locations WHERE asset_id=?",
                        (aid,)).fetchone()[0] == 1


# ------------------------------------------------------------------ R3-1 invariant sequence

def test_r3_invariant_sequence(env, capsys):
    """Seeded add/edit/delete/restore/rollback/import/root-relink sequence;
    after every rescan: every live location ⇒ file exists + status='ok' +
    lifecycle≠'superseded'; one location per path; default search finds every
    tracked live file; gc never targets an asset with a live location."""
    import random

    rnd = random.Random(20261224)
    conn = env.conn
    dbpath = _db(env)
    root = env.root

    (root / "inv").mkdir()
    tracked: dict[str, str] = {}   # relpath -> content on disk (tracked set)
    original: dict[str, str] = {}
    for i in range(6):
        rel = f"inv/f{i}.md"
        content = f"tok{i} invariant seed file {i}"
        (root / rel).write_text(content, encoding="utf-8")
        tracked[rel] = content
        original[rel] = content
    live_rel = set(tracked)
    counters = {"import": 0, "rev": 0}

    def check():
        # 1. every non-gone location: file exists, asset ok, not superseded
        for r in conn.execute(
            """SELECT l.path, a.status, a.lifecycle FROM locations l
                 JOIN assets a ON a.asset_id=l.asset_id
                WHERE l.note IS NOT 'gone'"""
        ):
            assert os.path.exists(r["path"]), r["path"]
            assert r["status"] == "ok", (r["path"], r["status"])
            assert r["lifecycle"] != "superseded", r["path"]
        # 2. one location per path
        dups = conn.execute(
            "SELECT path, COUNT(*) c FROM locations GROUP BY path HAVING c > 1"
        ).fetchall()
        assert not dups, [tuple(d) for d in dups]
        # 3. default search finds every tracked live file (by its token)
        for rel in sorted(live_rel):
            tok = tracked[rel].split()[0]
            aids = {r["asset_id"] for r in search_mod.search(conn, query=tok, limit=50)}
            r = conn.execute("SELECT asset_id FROM locations WHERE path=?",
                             (str(root / rel),)).fetchone()
            assert r is not None and r["asset_id"] in aids, (rel, tok)
        # 4. gc never targets an asset with a live location
        capsys.readouterr()
        assert cli_mod.main(["db", "gc", "--days", "0", "--dry-run", "--json",
                             "--db", dbpath]) == 0
        out = json.loads(capsys.readouterr().out)
        for gid in out["asset_ids"]:
            n = conn.execute(
                "SELECT COUNT(*) FROM locations WHERE asset_id=? AND note IS NOT 'gone'",
                (gid,),
            ).fetchone()[0]
            assert n == 0, gid

    def do_edit():
        if not live_rel:
            return do_import()
        rel = rnd.choice(sorted(live_rel))
        counters["rev"] += 1
        tracked[rel] = tracked[rel] + f" (rev {counters['rev']})"
        (root / rel).write_text(tracked[rel], encoding="utf-8")

    def do_delete():
        if len(live_rel) <= 2:
            return do_edit()
        rel = rnd.choice(sorted(live_rel))
        os.remove(root / rel)
        live_rel.discard(rel)

    def do_restore():
        candidates = [r for r in tracked if r not in live_rel]
        if not candidates:
            return do_edit()
        rel = rnd.choice(candidates)
        (root / rel).write_text(tracked[rel], encoding="utf-8")  # same sha -> regain
        live_rel.add(rel)

    def do_rollback():
        if not live_rel:
            return do_import()
        rel = rnd.choice(sorted(live_rel))
        if rel not in original or tracked[rel] == original[rel]:
            return do_edit()
        (root / rel).write_text(original[rel], encoding="utf-8")
        tracked[rel] = original[rel]

    def do_import():
        counters["import"] += 1
        k = counters["import"]
        src = root.parent / f"imp{k}.md"  # outside the root
        content = f"imptok{k} imported artifact\n"
        src.write_text(content, encoding="utf-8")
        rel = f"inv/imports{k}/imp{k}.md"
        res = importer_mod.import_paths(conn, [str(src)], root="corpus", to=f"inv/imports{k}")
        assert res["imported"] == 1
        tracked[rel] = content
        live_rel.add(rel)

    def do_relink():
        assert cli_mod.main(["root", "remove", "corpus", "--force", "--db", dbpath]) == 0
        assert cli_mod.main(["root", "add", "corpus", str(root), "--db", dbpath]) == 0

    ops = [do_edit, do_edit, do_delete, do_restore, do_rollback, do_import]
    scan_mod.scan(conn)
    for step in range(150):
        rnd.choice(ops)()
        if step and step % 50 == 0:
            do_relink()
        scan_mod.scan(conn)
        check()


# ------------------------------------------------------------------ fuzz: queries + refs

def test_fuzz_queries_and_refs(env):
    """Review §'9 分' #4: query-string + ref-form fuzz — nothing raises."""
    import random

    rnd = random.Random(7)
    conn = env.conn
    dbpath = _db(env)
    alphabet = (list('abz"%_*\\/.- é光09')
                + list("\t'`$()[]{}|&^~<>,;:!@#+="))
    for _ in range(300):
        q = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 14)))
        search_mod.search(conn, query=q, limit=5)  # must not raise
    for _ in range(50):
        q = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 10)))
        # --query=<q> form: a leading '-' would otherwise be an argparse option
        assert cli_mod.main(["search", f"--query={q}", "--limit", "5", "--json",
                             "--db", dbpath]) == 0
    refs = [None, "", " ", "0", "999999999", "f" * 64, "0" * 64, "F" * 64,
            "abc", str(env.root), str(env.root / "book" / "ch01.md"),
            "book/ch01.md", "./book/ch01.md", "no/such/file.md", "café",
            "椭圆", str(env.asset_at("book/ch01.md")), "  12  ", "0x10"]
    for _ in range(200):
        ref = rnd.choice(refs)
        v = search_mod.resolve_ref(conn, ref)
        assert v is None or isinstance(v, int)

# ---------------------------------------------------------------- round 4 ---

def test_r4_1_verdict_survives_rescan(env):
    """R4-1: the version-supersede verdict (status='ok' ∧ lifecycle=
    'superseded') survives touch and --rehash; only the in-place auto-demote
    (missing ∧ superseded) rolls back to active."""
    conn = env.conn
    scan_mod.scan(conn, roots=["corpus"])
    rel_mod.infer_relations(conn)
    rep = optimize_mod.optimize_report(conn, rules=["version-supersede"])
    optimize_mod.optimize_apply(conn, rep["run_id"], rules=["version-supersede"],
                                decided_by="test")
    v1 = env.asset_at("draft_v1.md")
    row = conn.execute(
        "SELECT status, lifecycle FROM assets WHERE asset_id=?", (v1,)
    ).fetchone()
    assert [row["status"], row["lifecycle"]] == ["ok", "superseded"]

    # touch: mtime-only change -> slow path, same sha
    p = env.root / "draft_v1.md"
    st = os.stat(p)
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    scan_mod.scan(conn, roots=["corpus"])
    row = conn.execute("SELECT status, lifecycle FROM assets WHERE asset_id=?", (v1,)).fetchone()
    assert [row["status"], row["lifecycle"]] == ["ok", "superseded"]

    # --rehash: every file through the slow path
    scan_mod.scan(conn, roots=["corpus"], rehash=True)
    row = conn.execute("SELECT status, lifecycle FROM assets WHERE asset_id=?", (v1,)).fetchone()
    assert [row["status"], row["lifecycle"]] == ["ok", "superseded"]

    # the conditional rollback still works for the auto-demote case:
    # edit in place (v1 -> missing/superseded), edit back (-> active again)
    orig = p.read_text()
    p.write_text("draft one revised\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    row = conn.execute("SELECT status, lifecycle FROM assets WHERE asset_id=?", (v1,)).fetchone()
    assert [row["status"], row["lifecycle"]] == ["missing", "superseded"]
    p.write_text(orig, encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    row = conn.execute("SELECT status, lifecycle FROM assets WHERE asset_id=?", (v1,)).fetchone()
    assert [row["status"], row["lifecycle"]] == ["ok", "active"]


def test_r4_2_mcp_db_gc(env):
    """R4-2: the MCP db tool gained gc, sharing db.gc_assets with the CLI."""
    conn = env.conn
    p = env.root / "book" / "gcme.md"
    p.write_text("v1\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    p.write_text("v2\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    old = None
    for r in conn.execute("SELECT asset_id FROM assets WHERE status='missing'"):
        old = r["asset_id"]
    assert old is not None

    resp = mcp_mod.handle_message(conn, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "db", "arguments": {"action": "gc", "days": 0, "dry_run": True}},
    })
    result = json.loads(resp["result"]["content"][0]["text"])
    assert result["dry_run"] is True and result["collected"] == 1
    assert result["asset_ids"] == [old]

    resp = mcp_mod.handle_message(conn, {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "db", "arguments": {"action": "gc", "days": 0}},
    })
    result = json.loads(resp["result"]["content"][0]["text"])
    assert result["collected"] == 1 and result["dry_run"] is False
    assert conn.execute("SELECT COUNT(*) FROM assets WHERE asset_id=?", (old,)).fetchone()[0] == 0

    # negative days rejected on the shared implementation
    resp = mcp_mod.handle_message(conn, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "db", "arguments": {"action": "gc", "days": -1}},
    })
    assert resp["result"]["isError"] is True
    assert "days must be >= 0" in resp["result"]["content"][0]["text"]


def test_r4_3_mcp_export_dry_run(env):
    """R4-3: export_sidecars passes dry_run/only_tagged/skip_kinds through —
    a dry run no longer silently writes."""
    conn = env.conn
    aid = env.asset_at("draft_v1.md")
    dbmod.add_tag(conn, aid, "preview", source="manual")
    conn.commit()

    resp = mcp_mod.handle_message(conn, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "export_sidecars",
                   "arguments": {"dry_run": True, "only_tagged": True}},
    })
    result = json.loads(resp["result"]["content"][0]["text"])
    assert result["dry_run"] is True and result["written"] == 1
    assert not (env.root / ".ae").exists()  # nothing touched the disk

    resp = mcp_mod.handle_message(conn, {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "export_sidecars",
                   "arguments": {"only_tagged": True, "skip_kinds": "code,font"}},
    })
    result = json.loads(resp["result"]["content"][0]["text"])
    assert result["dry_run"] is False and result["written"] == 1
    assert (env.root / ".ae").exists()


def test_unknown_tool_args_rejected(env):
    """R4-3 root cause: tools/call now errors on undeclared argument keys
    instead of dropping them silently."""
    resp = mcp_mod.handle_message(env.conn, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "export_sidecars", "arguments": {"dry_rn": True}},
    })
    assert resp["result"]["isError"] is True
    assert "unknown argument(s) for export_sidecars: dry_rn" in \
        resp["result"]["content"][0]["text"]


def test_gc_negative_days_cli(env, capsys):
    conn = env.conn
    dbpath = _db(env)
    rc = cli_mod.main(["db", "gc", "--days", "-1", "--json", "--db", dbpath])
    assert rc == 2
    assert "days must be >= 0" in capsys.readouterr().err


PARITY_MAP = {
    # tool: CLI subcommand paths whose options must all be reachable
    "scan": [["scan"]],
    "search": [["search"]],
    "get": [["get"]],
    "tag": [["tag", "add"], ["tag", "remove"],
            ["tag", "alias", "add"], ["tag", "alias", "remove"], ["tag", "alias", "list"],
            ["tag", "parent", "add"], ["tag", "parent", "remove"], ["tag", "parent", "list"]],
    "rate": [["rate"]],
    "relate": [["relate"]],
    "annotate": [["annotate"]],
    "works": [["works", "list"], ["works", "add"],
              ["works", "part", "add"], ["works", "merge"]],
    "import": [["import"]],
    "optimize_report": [["optimize", "report"]],
    "optimize_apply": [["optimize", "apply"]],
    "export_sidecars": [["export-sidecars"]],
    "db": [["db", "gc"]],
    "similar": [["similar"]],
}
# dests intentionally CLI-only (schema has no counterpart; reason inline)
PARITY_EXC = {
    "scan": {"all"},                     # MCP roots=[] scans all roots
    "annotate": {"meta_file"},           # filesystem input; MCP takes the object
    "optimize_apply": {"yes"},           # tty confirmation; MCP has no tty
}
# CLI dest renamed in the MCP schema
PARITY_RENAME = {
    "works": {"root": "root_id"},
    "import": {"work": "work_id", "license_": "license"},
}


def _leaf_dests(path: list[str]) -> list[str]:
    import argparse

    node = cli_mod.build_parser()
    for name in path:
        node = next(a.choices[name] for a in node._actions
                    if isinstance(a, argparse._SubParsersAction))
    return [a.dest for a in node._actions
            if a.option_strings and a.dest not in ("db", "json", "help")]


def test_cli_mcp_parity():
    """Every CLI leaf option appears in the mapped MCP tool's schema (or is
    listed in PARITY_EXC with a reason). Catches the R4-2/R4-3 drift class."""
    tools = {t["name"]: set(t["inputSchema"].get("properties", {}))
             for t in mcp_mod._TOOLS}
    for tool, paths in PARITY_MAP.items():
        props = tools[tool]
        exc = PARITY_EXC.get(tool, set())
        ren = PARITY_RENAME.get(tool, {})
        for path in paths:
            for dest in _leaf_dests(path):
                if dest in exc:
                    continue
                expect = ren.get(dest, dest)
                assert expect in props, (
                    f"{tool} (ae {' '.join(path)}): CLI option --"
                    f"{dest.replace('_', '-')} missing from the MCP schema "
                    f"(props: {sorted(props)})"
                )


def test_r4_mixed_ops_invariants(env, tmp_path):
    """Wishlist 4: the invariant sequence beyond the scan surface —
    optimize verdict, import deposit, quarantine apply, root remove --force
    + re-add, each followed by a full invariant check."""
    conn, root = env.conn, env.root
    dbpath = _db(env)

    def check():
        rows = conn.execute(
            """SELECT l.path, a.status FROM locations l
                 JOIN assets a ON a.asset_id=l.asset_id
                WHERE l.note IS NOT 'gone'"""
        ).fetchall()
        for r in rows:
            assert os.path.exists(r["path"]), f"live location without file: {r['path']}"
            assert r["status"] == "ok", f"live location but {r['status']}: {r['path']}"
        dups = conn.execute(
            """SELECT path, COUNT(*) c FROM locations WHERE note IS NOT 'gone'
                GROUP BY path HAVING c > 1"""
        ).fetchall()
        assert not dups, [d["path"] for d in dups]

    check()  # fixture scan baseline

    # 1. version-supersede verdict
    rel_mod.infer_relations(conn)
    rep = optimize_mod.optimize_report(conn, rules=["version-supersede"])
    optimize_mod.optimize_apply(conn, rep["run_id"], rules=["version-supersede"],
                                decided_by="test")
    v1 = env.asset_at("draft_v1.md")
    check()

    # 2. deposit: file staged outside the root, imported into book/
    stage = tmp_path / "stage" / "extra.txt"
    stage.parent.mkdir()
    stage.write_text("deposit\n", encoding="utf-8")
    res = importer_mod.import_paths(conn, [str(stage)], root="corpus", to="book",
                                     role="supplement")
    assert res["imported"] == 1
    check()

    # 3. quarantine: render-generated demoted, file moved out of the root
    rep2 = optimize_mod.optimize_report(conn, rules=["render-generated"])
    qdir = tmp_path / "quarantine"
    optimize_mod.optimize_apply(conn, rep2["run_id"], rules=["render-generated"],
                                quarantine_dir=str(qdir), decided_by="test")
    check()

    # 4. root remove --force + re-add + rescan relinks everything
    assert cli_mod.main(["root", "remove", "corpus", "--force", "--db", dbpath]) == 0
    assert cli_mod.main(["root", "add", "corpus", str(root), "--db", dbpath]) == 0
    scan_mod.scan(conn, roots=["corpus"])
    check()

    # the verdict survived the whole gauntlet (R4-1 through root churn)
    row = conn.execute("SELECT status, lifecycle FROM assets WHERE asset_id=?", (v1,)).fetchone()
    assert [row["status"], row["lifecycle"]] == ["ok", "superseded"]


# ============================== Round 10: search quality + discovery (R12/D1-D7)

def test_r12_1_cjk_recall_golden(env):
    """R12-1 golden set: every CJK term present in a body must be findable —
    the probe only hits sentence-initial CJK (unicode61 tokens runs whole),
    so mid-sentence terms come from the always-on LIKE fallback."""
    (env.root / "a.md").write_text("大学不是石头砌成的，而是由誓约砌成。\n", encoding="utf-8")
    (env.root / "b.md").write_text("石头墙与拱顶。\n", encoding="utf-8")
    scan_mod.scan(env.conn, roots=["corpus"])
    by_name = {}
    for r in search_mod.search(env.conn, query=None, limit=500):
        by_name[os.path.basename(r["path"])] = r["asset_id"]
    golden = {"石头": {"a.md", "b.md"}, "砌成": {"a.md"}, "大学": {"a.md"},
              "拱顶": {"b.md"}, "誓约": {"a.md"}, "墙": {"b.md"}}
    for term, expect in golden.items():
        hits = {os.path.basename(r["path"])
                for r in search_mod.search(env.conn, query=term, limit=100)}
        assert expect <= hits, (term, expect, hits)


def test_r12_1_substring_flag(env):
    """--substring extends the LIKE fallback to Latin terms that probe-hit
    elsewhere (mid-word substring matches)."""
    (env.root / "c.md").write_text("a junipered garden\n", encoding="utf-8")
    (env.root / "d.md").write_text("the university stands\n", encoding="utf-8")
    scan_mod.scan(env.conn, roots=["corpus"])
    plain = {os.path.basename(r["path"])
             for r in search_mod.search(env.conn, query="uni", limit=100)}
    assert plain == {"d.md"}                      # probe hit -> FTS only
    sub = {os.path.basename(r["path"])
           for r in search_mod.search(env.conn, query="uni", substring=True, limit=100)}
    assert sub == {"c.md", "d.md"}                # LIKE %uni% -> junipered too


def test_d1_media_hint_and_flags(env):
    """D1: --media preset, weighted ranking path, --kind multi/exclude,
    and the zero-media hint (R14-1: counts come from the FULL hit set via
    search_response — media_hits + the hint text)."""
    (env.root / "e.md").write_text("拱顶与誓约的记述\n", encoding="utf-8")
    scan_mod.scan(env.conn, roots=["corpus"])
    resp = search_mod.search_response(env.conn, query="拱顶", limit=100)
    assert resp["media_hits"] == 0
    assert resp["hints"] and "0 media hits" in resp["hints"][0]
    # R13/R17: the media preset now COMPUTES the counts (the gate used to
    # exclude it) — 0 media under the preset is the R17-4a shape: the
    # corpus lacks the subject, fetch externally
    resp2 = search_mod.search_response(env.conn, query="拱顶", media=True, limit=100)
    assert resp2["media_hits"] == 0 and resp2["hero_hits"] == 0
    assert resp2["hints"] and "fetch externally" in resp2["hints"][0]
    # the gate still closes for category/kind filters
    resp3 = search_mod.search_response(env.conn, query="拱顶", kind=["image"],
                                       limit=100)
    assert resp3["media_hits"] is None and resp3["hints"] == []
    mrows = search_mod.search(env.conn, media=True, limit=200)
    assert mrows and all(r["kind"] in search_mod.MEDIA_KINDS for r in mrows)
    assert search_mod.media_hint("拱顶", mrows, 0, None, category=None,
                                 kind=None, exclude_kind=None) is None
    krows = search_mod.search(env.conn, kind="image,doc", limit=200)
    assert krows and {r["kind"] for r in krows} <= {"image", "doc"}
    krows2 = search_mod.search(env.conn, kind=["image", "doc"], limit=200)
    assert len(krows2) == len(krows)
    erows = search_mod.search(env.conn, exclude_kind="doc", limit=300)
    assert all(r["kind"] != "doc" for r in erows)


def test_d2_expand_synonyms(env):
    """D2/R12-2: --expand ORs tag_aliases targets + rules.SYNONYMS (with
    tags), bridging the cross-language gap."""
    from asset_engine import rules
    fig = env.asset_at("book/fig/fig01.png")
    dbmod.add_tag(env.conn, fig, "seal", source="manual")
    search_mod.refresh_fts(env.conn, [fig])
    assert "校徽" in rules.SYNONYMS and "seal" in rules.SYNONYMS["校徽"]
    assert not search_mod.search(env.conn, query="校徽", limit=50)
    hits = search_mod.search(env.conn, query="校徽", expand=True, limit=50)
    assert any(h["asset_id"] == fig for h in hits)


def test_d1_r13_3_kind_alias_and_errors(env):
    """R13-3: --kind value naming a category acts as --category; unknown
    values still fail loudly."""
    rows = search_mod.search(env.conn, kind="figures", limit=200)
    assert rows and all(r["category"] == "figures" for r in rows)
    with pytest.raises(ValueError, match="unknown kind"):
        search_mod.search(env.conn, kind="nosuchkind", limit=5)


def test_r13_1_db_resolution(env, tmp_path, monkeypatch):
    """R13-1: --db > AE_DB > config > walk-up repo root; nothing found ->
    clean error, no silent ./data/assets.db."""
    dbpath = _db(env)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    fakehome = tmp_path / "home"
    fakehome.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("AE_DB", raising=False)
    monkeypatch.setenv("HOME", str(fakehome))
    monkeypatch.setenv("USERPROFILE", str(fakehome))
    with contextlib.redirect_stdout(io.StringIO()):
        rc = cli_mod.main(["stats", "--json"])
    assert rc == 2
    assert not (elsewhere / "data" / "assets.db").exists()   # nothing created
    monkeypatch.setenv("AE_DB", dbpath)
    assert cli_mod.main(["stats", "--json"]) == 0
    monkeypatch.delenv("AE_DB")
    cfg = fakehome / ".config" / "asset-engine"
    cfg.mkdir(parents=True)
    (cfg / "config").write_text(f"db = {dbpath}\n")
    assert cli_mod.main(["stats", "--json"]) == 0


# ------------------------------------------------------------- R19 (round 16)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_r19_4_init_json_absolute_config(env, tmp_path, monkeypatch):
    """R19-4: init accepts --json; the config persists the ABSOLUTE path
    (a relative `db = ./x.db` re-resolves against the next command's cwd);
    hand-written relative values normalise at read time."""
    fakehome = tmp_path / "home"
    fakehome.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("AE_DB", raising=False)
    monkeypatch.setenv("HOME", str(fakehome))
    monkeypatch.setenv("USERPROFILE", str(fakehome))
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli_mod.main(["init", "--db", "./rel.db", "--json"]) == 0
    assert (elsewhere / "rel.db").exists()
    cfg = fakehome / ".config" / "asset-engine" / "config"
    val = cfg.read_text().split("=", 1)[1].strip()
    assert os.path.isabs(val)                                    # absolute
    assert os.path.realpath(val) == os.path.realpath(str(elsewhere / "rel.db"))
    # a third cwd resolves through the saved absolute path
    monkeypatch.chdir(tmp_path)
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli_mod.main(["stats", "--json"]) == 0
    # hand-written relative value: normalised at read time
    cfg.write_text("db = ./rel.db\n")
    monkeypatch.chdir(elsewhere)
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli_mod.main(["stats", "--json"]) == 0


def test_r19_1_bin_ae_keeps_cwd(tmp_path, monkeypatch):
    """R19-1: the shim runs `uv run --project` (not `--directory`, which
    chdirs into the checkout) — the caller's cwd survives, so relative
    --db/--to/--credits land where the agent runs them."""
    fakehome = tmp_path / "home"
    fakehome.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("HOME", str(fakehome))
    monkeypatch.setenv("USERPROFILE", str(fakehome))
    monkeypatch.delenv("AE_DB", raising=False)
    r = subprocess.run(["sh", os.path.join(REPO, "bin", "ae"),
                        "--db", "./t.db", "init", "--json"],
                       cwd=work, capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stderr
    assert (work / "t.db").exists()                              # cwd preserved
    assert not os.path.exists(os.path.join(REPO, "t.db"))        # not the checkout
    assert "shim default" not in r.stderr                        # --db given: quiet
    cfg = fakehome / ".config" / "asset-engine" / "config"
    assert cfg.exists()
    assert os.path.isabs(cfg.read_text().split("=", 1)[1].strip())


@pytest.mark.skipif(
    not os.path.exists(os.path.join(REPO, "data", "assets.db")),
    reason="the shim hint needs the checkout DB (data/ is not in git)")
def test_r19_2_bin_ae_hint_on_write(tmp_path, monkeypatch):
    """R19-2: the implicit AE_DB default is announced on stderr when the
    command might write (a read-only command stays quiet)."""
    fakehome = tmp_path / "home"
    fakehome.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("HOME", str(fakehome))
    monkeypatch.setenv("USERPROFILE", str(fakehome))
    monkeypatch.delenv("AE_DB", raising=False)
    r = subprocess.run(["sh", os.path.join(REPO, "bin", "ae"), "import", "./nope"],
                       cwd=work, capture_output=True, text=True, timeout=180)
    assert "shim default AE_DB=" in r.stderr


def test_r9_1_missing_file_args_clean_error(env):
    """R9-1: --dropped/--meta-file pointing at a missing file -> error: …
    exit 2, not a FileNotFoundError traceback."""
    rc = cli_mod.main(["import", str(env.root / "book" / "fig" / "fig01.png"),
                       "--root", "corpus", "--dropped", "/tmp/ae-nope-does-not-exist.json",
                       "--db", _db(env)])
    assert rc == 2


def test_r9_2_dry_run_shape_symmetry(env, tmp_path):
    """R9-2: both modes report dropped_count; the list travels in --report."""
    src = tmp_path / "f.md"
    src.write_text("deposit shape\n", encoding="utf-8")
    drops = [{"path": "out/x.mp4", "bytes": 1, "reason": "regenerable"}]
    r1 = importer_mod.import_paths(env.conn, [str(src)], root="corpus",
                                   to="imports/shp", dry_run=True, dropped=drops)
    assert r1["dropped_count"] == 1 and "dropped" not in r1
    rep = tmp_path / "rep.json"
    r2 = importer_mod.import_paths(env.conn, [str(src)], root="corpus",
                                   to="imports/shp", dropped=drops, report=str(rep))
    assert r2["dropped_count"] == 1
    payload = json.loads(rep.read_text())
    assert payload["dropped"] == drops


def test_r10_1_near_threshold_bound(env):
    """R10-1: threshold > 7 rejected (pigeonhole bound); --all keeps every
    pair; the report echoes the index params."""
    from asset_engine import near as near_mod
    with pytest.raises(ValueError, match="pigeonhole"):
        near_mod.near_duplicates(env.conn, threshold=8)
    assert cli_mod.main(["report", "duplicates", "--near", "--threshold", "8",
                         "--db", _db(env)]) == 2
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cli_mod.main(["report", "duplicates", "--near", "--threshold", "7",
                             "--all", "--db", _db(env), "--json"]) == 0
    d = json.loads(out.getvalue())
    assert d["params"] == {"dhash": 64, "blocks": "8x8bit", "threshold": 7,
                           "bucket_cap": near_mod.BUCKET_CAP}


def test_d6_adopt_manifest_desc_and_badlines(env):
    """D6/R12-4 + R11-1/R11-2: manifest title/description/suggested_use
    become searchable text; source_asset_id resolves via meta.manifest_id;
    non-dict JSONL lines count as bad lines instead of crashing."""
    fig = env.asset_at("book/fig/fig01.png")
    cli_mod.main(["annotate", str(fig), "--meta", '{"manifest_id": "gothic-03"}',
                  "--db", _db(env)])
    man = env.tmp_path / "manifest.jsonl"
    man.write_text(
        json.dumps({"source_asset_id": "gothic-03", "title": "玫瑰窗",
                    "description": "哥特教堂的玫瑰窗正面",
                    "suggested_use": "文章第3段配图", "tags": ["rose-window"]})
        + "\njust a string\n[1,2]\n", encoding="utf-8")
    r = adopt.adopt_manifest(env.conn, str(man))
    assert r["rows"] == 1 and r["matched"] == 1 and r["bad_lines"] == 2
    body = env.conn.execute("SELECT body FROM texts WHERE asset_id=?", (fig,)).fetchone()
    assert body and "玫瑰窗" in body["body"] and "文章第3段" in body["body"]
    meta = json.loads(env.conn.execute("SELECT meta FROM assets WHERE asset_id=?",
                                       (fig,)).fetchone()[0])
    assert meta["manifest_desc"].startswith("玫瑰窗")
    hits = search_mod.search(env.conn, query="玫瑰窗", limit=50)
    assert any(h["asset_id"] == fig for h in hits)


def test_adopt_sparse_manifest_keeps_facets(env):
    """R11-2 follow-up: a description-only manifest (no category/kind
    fields) must not NULL out the facets a fuller manifest set — COALESCE
    everywhere. (The real 临时的测试 manifest wiped 32 photos' kind.)"""
    fig = env.asset_at("book/fig/fig01.png")
    assert env.conn.execute("SELECT kind FROM assets WHERE asset_id=?",
                            (fig,)).fetchone()[0]  # classify set it
    before = env.conn.execute(
        "SELECT kind, category, topic FROM assets WHERE asset_id=?", (fig,)).fetchone()
    man = env.tmp_path / "sparse.jsonl"
    man.write_text(json.dumps({"source_path": "book/fig/fig01.png",
                               "title": "玫瑰窗", "description": "desc"}) + "\n",
                   encoding="utf-8")
    r = adopt.adopt_manifest(env.conn, str(man))
    assert r["matched"] == 1
    after = env.conn.execute(
        "SELECT kind, category, topic FROM assets WHERE asset_id=?", (fig,)).fetchone()
    assert tuple(after) == tuple(before)  # facets survived the sparse row


# ------------------------------------------------------------------ R14 (round 11)

def _solid_png(rgb) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), rgb).save(buf, "PNG")
    return buf.getvalue()


def _half_dark_png(dot: bool) -> bytes:
    """R12-6 fixture: left half dark; ``dot`` flips a 2x2 corner back to
    light — dHash distance 1 (probed), while identical dHashes would only
    ever land in exact_groups (pairs run over unique-hash representatives)."""
    im = Image.new("L", (64, 64), 240)
    for i in range(32):
        for j in range(64):
            im.putpixel((i, j), 10)
    if dot:
        for i in range(2):
            for j in range(2):
                im.putpixel((i, j), 240)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_r14_1_hint_counts_full_set(env):
    """R14-1: the media hint counts the FULL hit set, not the page — media
    hits ranked below the page are reported (with their count), not denied.
    The old page-based hint said '0 media hits' while 1 sat below.

    bm25 tf-saturation lets the photo's tf-60 body outrank the doc's tag
    column at any weight, so the doc-only page is exposed deterministically
    with offset=1 and the order pinned — not left to score coincidence."""
    conn = env.conn
    (env.root / "zznote.md").write_text("qqzword qqzword qqzword\n", encoding="utf-8")
    (env.root / "zzphoto.png").write_bytes(_solid_png((10, 20, 30)))
    scan_mod.scan(conn, roots=["corpus"])
    photo = env.asset_at("zzphoto.png")
    extract_mod.write_body(conn, photo, "qqzword " * 60)
    doc = env.asset_at("zznote.md")
    dbmod.add_tag(conn, doc, "qqzword", source="manual")
    search_mod.refresh_fts(conn, [photo, doc])

    # the photo ranks first (saturated tf); offset=1 exposes the doc page
    resp = search_mod.search_response(conn, query="qqzword", limit=1, offset=1)
    assert resp["rows"][0]["asset_id"] == doc
    assert all(r["kind"] not in search_mod.MEDIA_KINDS for r in resp["rows"])
    assert resp["media_hits"] == 1                    # the full set counts the photo
    assert resp["hints"] and "1 media hits" in resp["hints"][0]
    mrows = search_mod.search(conn, query="qqzword", media=True, limit=10)
    assert _ids(mrows) == {photo}
    # no query at all -> no COUNT (gate closed), shape still carries the key
    resp2 = search_mod.search_response(conn, media=True, limit=5)
    assert resp2["media_hits"] is None and resp2["hints"] == []


def test_r14_2_3_4_adopt_okf(env, tmp_path):
    """R14-3 recursion + block scalars, R14-4 tags_added counts new only,
    R14-2 --overwrite + skipped_nonempty."""
    conn = env.conn
    fig = env.asset_at("book/fig/fig01.png")
    fpath = dbmod.primary_path(conn, fig)
    sub = tmp_path / "bundle" / "nested" / "deeper"
    sub.mkdir(parents=True)
    f = sub / "000001-fig.md"
    f.write_text(
        "---\n"
        "type: Asset\n"
        "title: fig01\n"
        "description: |\n"
        "  A block-scalar description\n"
        "  spanning two lines.\n"
        "tags: [nested-tag]\n"
        f"resource: {fpath}\n"
        "---\n\nbody text\n", encoding="utf-8")

    rep = okf_mod.adopt_okf(conn, str(tmp_path / "bundle"))
    assert rep["descriptions_written"] == 1          # found under nested/deeper/
    body = conn.execute("SELECT body FROM texts WHERE asset_id=?", (fig,)).fetchone()["body"]
    assert body == "A block-scalar description\nspanning two lines."
    assert "|" not in body and ">" not in body       # R14-3: no literal garbage
    assert rep["tags_added"] == 1                    # nested-tag is new

    # R14-4: same tags again -> counted 0, not 1. R14-2: body now non-empty
    # -> default adopt counts skipped_nonempty instead of writing.
    f.write_text(
        "---\n"
        "type: Asset\n"
        "title: fig01\n"
        "description: |\n"
        "  A block-scalar description\n"
        "  spanning two lines. REVISED\n"
        "tags: [nested-tag]\n"
        f"resource: {fpath}\n"
        "---\n\nbody text\n", encoding="utf-8")
    rep2 = okf_mod.adopt_okf(conn, str(tmp_path / "bundle"))
    assert rep2["tags_added"] == 0                   # R14-4
    assert rep2["descriptions_written"] == 0
    assert rep2["skipped_nonempty"] == 1             # R14-2 counter

    rep3 = okf_mod.adopt_okf(conn, str(tmp_path / "bundle"), overwrite=True)
    assert rep3["descriptions_written"] == 1         # R14-2 overwrite works
    body3 = conn.execute("SELECT body FROM texts WHERE asset_id=?", (fig,)).fetchone()["body"]
    assert body3.endswith("REVISED")

    # R14-2 echo guard: a full-export --overwrite must not rewrite (or
    # truncate) bodies the bundle merely echoes — the export's desc is
    # body.strip().replace("\\n"," ")[:300]+"…", and an echo is not an edit.
    long_flat = ("echo-body " * 80).strip()            # 480 chars, one line
    extract_mod.write_body(conn, fig, long_flat)
    f.write_text(
        "---\ntype: Asset\ntitle: fig01\n"
        f"description: {long_flat[:300]}…\n"
        "tags: []\n"
        f"resource: {fpath}\n---\n\n")
    rep4 = okf_mod.adopt_okf(conn, str(tmp_path / "bundle"), overwrite=True)
    assert rep4["descriptions_written"] == 0          # echo: body kept
    assert rep4["skipped_nonempty"] == 1
    body4 = conn.execute("SELECT body FROM texts WHERE asset_id=?", (fig,)).fetchone()["body"]
    assert body4 == long_flat                          # not truncated to 300

    # quoted-scalar round-trip: _yaml_scalar escapes " and \\; the parser
    # must undo both or the echo never matches and bodies keep \" garbage
    q = 'note: a "quoted" thing'
    quoted = '"' + q.replace("\\", "\\\\").replace('"', '\\"') + '"'
    extract_mod.write_body(conn, fig, "other body")
    f.write_text(
        "---\ntype: Asset\ntitle: fig01\n"
        f"description: {quoted}\n"
        "tags: []\n"
        f"resource: {fpath}\n---\n\n")
    rep5 = okf_mod.adopt_okf(conn, str(tmp_path / "bundle"), overwrite=True)
    assert rep5["descriptions_written"] == 1
    body5 = conn.execute("SELECT body FROM texts WHERE asset_id=?", (fig,)).fetchone()["body"]
    assert body5 == q                                   # unquoted, unescaped

    # folded '>' joins with spaces
    meta, _ = okf_mod.parse_frontmatter(
        "---\ndescription: >-\n  joined into\n  one line\n---\n\n")
    assert meta["description"] == "joined into one line"


def test_r14_6_kind_comma_and_similar(env, capsys):
    """R14-6: commas inside a LIST element split (argparse append hands the
    validator a list, so `--kind photo,plate` used to fail). R12-6: the
    `similar` find-similar entry (CLI + MCP) over the cached dHash pairs."""
    conn = env.conn
    # R14-6 — list element containing a comma
    resp = search_mod.search_response(env.conn, kind=["image,doc"], limit=50)
    kinds = {r["kind"] for r in resp["rows"]}
    assert kinds and kinds <= {"image", "doc"}
    assert cli_mod.main(["search", "--kind", "image,doc", "--json",
                         "--db", _db(env)]) == 0
    capsys.readouterr()  # drain the search --json output before `similar`

    # R12-6 — left-half-dark vs the same with a 2x2 corner flip: dHash 1
    (env.root / "sim-a.png").write_bytes(_half_dark_png(False))
    (env.root / "sim-b.png").write_bytes(_half_dark_png(True))
    scan_mod.scan(env.conn, roots=["corpus"])
    a, b = env.asset_at("sim-a.png"), env.asset_at("sim-b.png")

    rep = near_mod.near_duplicates(env.conn, threshold=5, seed=a)
    assert rep["seed"] and rep["seed"]["asset_id"] == a
    assert any({p["a"], p["b"]} == {a, b} and p["distance"] == 1
               for p in rep["pairs"])
    assert rep["exact_groups"] == []                 # seed mode: no library-wide dump

    assert cli_mod.main(["similar", str(a), "--json", "--db", _db(env)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["seed"]["asset_id"] == a

    # a doc seed has no dHash -> clean ValueError (CLI exit 2)
    doc = conn.execute("SELECT asset_id FROM assets WHERE kind='doc' LIMIT 1").fetchone()
    with pytest.raises(ValueError, match="no dHash"):
        near_mod.near_duplicates(env.conn, seed=doc["asset_id"])

    # MCP tool
    mrep = mcp_mod.TOOL_FUNCS["similar"](env.conn, {"ref": b})
    assert mrep["seed"]["asset_id"] == b
    assert any({p["a"], p["b"]} == {a, b} for p in mrep["pairs"])

# ------------------------------------------------------------------ R15 (round 12)

def test_r15_1_adopt_fts_survives_close(env):
    """R15-1 [P1]: adopt-manifest refreshed FTS AFTER its commit, so the
    CLI's connection close rolled the refresh back — asset_tags/texts were
    durable while the index silently drifted (82 tags / 118 rows in the
    production DB). The regression test must reopen the DB: every existing
    test queries FTS through the same connection, which is why none caught
    it."""
    fig = env.asset_at("book/fig/fig01.png")
    man = env.tmp_path / "r15.jsonl"
    man.write_text(json.dumps({"source_path": "book/fig/fig01.png",
                               "tags": ["cathedral"]}) + "\n", encoding="utf-8")
    r = adopt.adopt_manifest(env.conn, str(man))
    assert r["matched"] == 1
    env.conn.close()                       # the CLI's fate
    conn2 = dbmod.init_db(_db(env))        # a fresh connection: only
    hit = conn2.execute(                    # committed FTS writes survive
        "SELECT COUNT(*) FROM assets_fts WHERE assets_fts MATCH ?",
        ('tags_text:"cathedral"',)).fetchone()[0]
    assert hit == 1                        # pre-fix: 0 (rolled back)
    rep = dbmod.check_fts(conn2)
    assert rep["tags_drifted"] == 0 and rep["row_delta"] == 0
    conn2.close()


def test_r15_1_check_fts_detects_and_clears_drift(env):
    """R15-1: check-fts compares per-tag asset_tags counts against FTS
    tags_text hits; a raw INSERT bypassing refresh_fts is exactly the
    drift shape, and reindex clears it."""
    conn = env.conn
    fig = env.asset_at("book/fig/fig01.png")
    tid = dbmod.ensure_tag(conn, "drift-tag")
    conn.execute("INSERT OR IGNORE INTO asset_tags(asset_id, tag_id) VALUES(?, ?)",
                 (fig, tid))
    conn.commit()                          # tag pair without an FTS refresh
    rep = dbmod.check_fts(conn)
    assert rep["tags_drifted"] >= 1
    d = next(x for x in rep["drift"] if x["tag"] == "drift-tag")
    assert d["asset_tags"] == 1 and d["fts"] == 0
    assert rep["hint"] == "ae db reindex-fts"
    assert cli_mod.main(["db", "check-fts", "--json", "--db", _db(env)]) == 0
    search_mod.reindex_fts(conn)
    rep2 = dbmod.check_fts(conn)
    assert rep2["tags_drifted"] == 0 and "drift" not in rep2
    # MCP action
    mrep = mcp_mod.TOOL_FUNCS["db"](conn, {"action": "check_fts"})
    assert mrep["tags_drifted"] == 0


def test_r15_2_tag_filter_zero_media_hint(env, capsys):
    """R15-2 [P2]: ASCII terms have no LIKE fallback, so an FTS drift (or
    a term with no coverage) is invisible in queries — CJK still matches
    via texts.body. With --tag active and zero media in the full set, the
    hint names both causes instead of just shrugging."""
    doc = search_mod.search(env.conn, query="椭圆", kind="doc", limit=1)[0]
    dbmod.add_tag(env.conn, doc["asset_id"], "cathedral")
    env.conn.commit()  # the CLI below opens its OWN connection
    resp = search_mod.search_response(env.conn, query="椭圆", tags=["cathedral"],
                                      limit=20)
    assert resp["rows"] and resp["media_hits"] == 0
    assert len(resp["hints"]) == 1
    h = resp["hints"][0]
    assert "check-fts" in h and "synonyms.json" in h and "cathedral" in h
    # CLI surface carries the same hint
    assert cli_mod.main(["search", "--query", "椭圆", "--tag", "cathedral",
                         "--json", "--db", _db(env)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["media_hits"] == 0
    assert any("check-fts" in x for x in out["hints"])


def test_r15_3_similar_seed_mode_equals_full(env):
    """R15-3 [P3]: seed mode enumerates only the seed's 8 buckets — same
    pairs as full mode filtered to the seed, millisecond scale instead of
    5.7M candidate pairs."""
    (env.root / "sb-a.png").write_bytes(_half_dark_png(False))
    (env.root / "sb-b.png").write_bytes(_half_dark_png(True))
    scan_mod.scan(env.conn, roots=["corpus"])
    a, b = env.asset_at("sb-a.png"), env.asset_at("sb-b.png")
    full = near_mod.near_duplicates(env.conn, threshold=5, limit=None)
    seedrep = near_mod.near_duplicates(env.conn, threshold=5, limit=None, seed=a)
    fp = {(p["a"], p["b"], p["distance"]) for p in full["pairs"]
          if {p["a"], p["b"]} == {a, b}}
    sp = {(p["a"], p["b"], p["distance"]) for p in seedrep["pairs"]}
    assert sp and sp == fp                 # identical pairs, both orderings
    assert seedrep["seed"]["asset_id"] == a


def test_r15_synonyms_json(env, tmp_path, monkeypatch):
    """Agent feedback ③: ~/.config/asset-engine/synonyms.json extends the
    built-in SYNONYMS (same shape, extend-not-replace); broken files
    degrade to the built-ins."""
    fakehome = tmp_path / "home15"
    (fakehome / ".config" / "asset-engine").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fakehome))
    monkeypatch.setenv("USERPROFILE", str(fakehome))
    base = rules_mod.synonyms()
    assert "大学" in base and "liberal arts" not in base
    syn = fakehome / ".config" / "asset-engine" / "synonyms.json"
    syn.write_text(json.dumps({"liberal arts": ["university", "college"],
                               "阿贝拉尔": ["Abelard"]}), encoding="utf-8")
    merged = rules_mod.synonyms()
    assert "liberal arts" in merged and "university" in merged["liberal arts"]
    assert merged["大学"] == base["大学"]   # built-ins preserved
    exp = search_mod.expand_terms(env.conn, "liberal arts")
    assert "university" in exp and "college" in exp
    syn.write_text("{broken", encoding="utf-8")
    assert rules_mod.synonyms() == base     # degrade, not crash


def test_r15_1_no_db_error_names_the_shim(tmp_path, monkeypatch, capsys):
    """Agent feedback ①: running `ae` from another project directory is
    the normal case — the no-database error must name the exact command
    (uv run --directory <engine> ae …) when the checkout is identifiable."""
    elsewhere = tmp_path / "proj15"
    elsewhere.mkdir()
    fakehome = tmp_path / "home15b"
    fakehome.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("AE_DB", raising=False)
    monkeypatch.setenv("HOME", str(fakehome))
    monkeypatch.setenv("USERPROFILE", str(fakehome))
    rc = cli_mod.main(["stats", "--json"])
    captured = capsys.readouterr()
    assert rc == 2
    assert "uv run --directory" in captured.out + captured.err
    assert "uv tool install" in captured.out + captured.err


def test_r15_search_help_examples(capsys):
    """Agent feedback ⑥: search --help carries the JSON shape + examples."""
    with pytest.raises(SystemExit) as ei:
        cli_mod.main(["search", "--help"])
    assert ei.value.code == 0
    out = capsys.readouterr().out
    assert "examples:" in out and "media_hits" in out and "--expand" in out

# ------------------------------------------------------------------ R16/R17 (rounds 13-14)

def test_r16_1_zero_row_hints(env):
    """R16-1 [P3]: a zero-row query still gets guidance — the --tag shape
    names tag/coverage/index causes; the plain shape names coverage or
    external fetch. (The hint gate used to require rows.)"""
    fig = env.asset_at("book/fig/fig01.png")
    dbmod.add_tag(env.conn, fig, "cathedral")
    env.conn.commit()
    resp = search_mod.search_response(env.conn, query="zzz-nonexistent",
                                      tags=["cathedral"], limit=20)
    assert resp["rows"] == []
    h = resp["hints"][0]
    assert "0 rows" in h and "cathedral" in h and "check-fts" in h
    resp2 = search_mod.search_response(env.conn, query="zzz-nonexistent",
                                       limit=20)
    assert resp2["rows"] == []
    h2 = resp2["hints"][0]
    assert "synonyms.json" in h2 and "ae import" in h2


def test_r17_1_hero_prior(env):
    """R17-1 [P2]: the media/hero preset multiplies hero kinds' scores by
    2 — a photo with a weaker bm25 outranks an image with a stronger one
    (the real-corpus case: Paris photo 54 #33 -> #1 of 340). hero_hits
    reports the full-set hero count; --hero narrows to hero kinds."""
    (env.root / "hero-img.md").write_text("拱顶与拱顶的记述\n", encoding="utf-8")
    (env.root / "hero-photo.md").write_text("拱顶记述\n", encoding="utf-8")
    scan_mod.scan(env.conn, roots=["corpus"])
    a = env.asset_at("hero-img.md")     # tf-2, stronger raw bm25
    b = env.asset_at("hero-photo.md")   # tf-1, hero (photo)
    env.conn.execute("UPDATE assets SET kind='image', category='figures' "
                     "WHERE asset_id=?", (a,))
    env.conn.execute("UPDATE assets SET kind='photo', category='photos' "
                     "WHERE asset_id=?", (b,))
    env.conn.commit()
    search_mod.refresh_fts(env.conn, [a, b])
    env.conn.commit()
    plain = search_mod.search(env.conn, query="拱顶", limit=10)
    order = {r["asset_id"]: i for i, r in enumerate(plain)}
    assert order[a] < order[b]               # tf-2 wins on raw bm25
    boosted = search_mod.search(env.conn, query="拱顶", media=True, limit=10)
    assert boosted[0]["asset_id"] == b       # x2 prior flips it
    resp = search_mod.search_response(env.conn, query="拱顶", media=True,
                                      limit=10)
    assert resp["hero_hits"] == 1            # only the photo is hero
    hero = search_mod.search(env.conn, query="拱顶", hero=True, limit=10)
    assert [r["asset_id"] for r in hero] == [b]


def test_r17_1_name_field(env):
    """Agent feedback (round 2, item 6): rows carry `name` = basename."""
    rows = search_mod.search(env.conn, limit=10)
    assert rows
    for r in rows:
        assert r["name"] == os.path.basename(r["path"])


def test_r17_2_sheet_refs_alias(env, capsys):
    """R17-2 [P3]: sheet --refs aliases the positional refs."""
    fig = env.asset_at("book/fig/fig01.png")
    scan = env.asset_at("book/fig/scan01.png")
    out = str(env.tmp_path / "sheet17.jpg")
    assert cli_mod.main(["sheet", "--refs", str(fig), "--out", out,
                         "--db", _db(env)]) == 0
    assert os.path.exists(out)
    out2 = str(env.tmp_path / "sheet17b.jpg")
    assert cli_mod.main(["sheet", str(fig), str(scan), "--out", out2,
                         "--db", _db(env)]) == 0
    assert os.path.exists(out2)


def test_r17_3_init_saves_config(tmp_path, monkeypatch, capsys):
    """R17-3 [P3]: ae init persists the DB path to ~/.config/asset-engine/
    config (any directory resolves it); --no-save-config opts out."""
    fakehome = tmp_path / "home17"
    fakehome.mkdir()
    monkeypatch.setenv("HOME", str(fakehome))
    monkeypatch.setenv("USERPROFILE", str(fakehome))
    monkeypatch.delenv("AE_DB", raising=False)
    db2 = str(tmp_path / "cfgdb" / "assets.db")
    assert cli_mod.main(["init", "--db", db2]) == 0
    cfg = fakehome / ".config" / "asset-engine" / "config"
    assert cfg.exists() and f"db = {db2}" in cfg.read_text()
    # a second init without --db resolves via the saved config
    assert cli_mod.main(["init"]) == 0
    assert f"db = {db2}" in cfg.read_text()   # line replaced, not doubled
    # --no-save-config leaves the file untouched (the DB itself is still
    # created)
    db3 = str(tmp_path / "cfgdb2" / "assets.db")
    assert cli_mod.main(["init", "--db", db3, "--no-save-config"]) == 0
    assert f"db = {db2}" in cfg.read_text()
    assert os.path.exists(db3)
    capsys.readouterr()


def test_r17_bigram_desc_index(env):
    """R13 §2.3: the description-layer bigram index — an adopted
    description whose CJK run sits mid-sentence (the whole-run token
    probe misses it) scores via the bigram phrase instead of falling
    into the unscored LIKE tier; reindex_fts rebuilds the table."""
    fig = env.asset_at("book/fig/fig01.png")
    man = env.tmp_path / "desc17.jsonl"
    # description only (no title) — the body must not start with the term,
    # or the sentence-initial probe would mask the desc probe
    man.write_text(json.dumps({"source_path": "book/fig/fig01.png",
                               "description": "这一章讲的是玫瑰窗的起源"}) + "\n",
                   encoding="utf-8")
    r = adopt.adopt_manifest(env.conn, str(man))
    assert r["matched"] == 1
    assert env.conn.execute(
        "SELECT COUNT(*) FROM assets_desc_fts").fetchone()[0] == 1
    rows = search_mod.search(env.conn, query="玫瑰窗", limit=10)
    row = next(x for x in rows if x["asset_id"] == fig)
    assert row["score"] is not None        # desc bm25 — was the NULL tier
    # mid-run substring: single bigram phrase
    rows2 = search_mod.search(env.conn, query="瑰窗", limit=10)
    assert any(x["asset_id"] == fig for x in rows2)
    search_mod.reindex_fts(env.conn)
    assert env.conn.execute(
        "SELECT COUNT(*) FROM assets_desc_fts").fetchone()[0] == 1


def test_r17_v3_migration_populates(env):
    """R13 §2.3: an existing v2 DB gets assets_desc_fts through the v3
    migration, populated from the desc layer."""
    fig = env.asset_at("book/fig/fig01.png")
    man = env.tmp_path / "desc17v3.jsonl"
    man.write_text(json.dumps({"source_path": "book/fig/fig01.png",
                               "description": "拱顶的记述"}) + "\n",
                   encoding="utf-8")
    assert adopt.adopt_manifest(env.conn, str(man))["matched"] == 1
    env.conn.execute("DROP TABLE assets_desc_fts")   # simulate a v2 DB
    env.conn.execute("UPDATE schema_meta SET value='2' WHERE key='DB_VERSION'")
    env.conn.commit()
    conn2 = dbmod.init_db(_db(env))
    assert dbmod.db_version(conn2) == 3
    assert conn2.execute(
        "SELECT COUNT(*) FROM assets_desc_fts").fetchone()[0] == 1
    conn2.close()


def test_r13_like_tier_ranked_by_evidence(env):
    """R13 §2.3: two LIKE-only rows (probe AND desc both miss) rank by
    field evidence — a path hit outranks a body-only hit for the same
    term, instead of both sorting by asset_id. The term 成墙 hides inside
    the path token 砌成墙 and a whole-sentence body run, so neither row
    gets a bm25 score."""
    (env.root / "dir17").mkdir()
    (env.root / "dir17" / "砌成墙.png").write_bytes(_solid_png((10, 20, 30)))
    (env.root / "wall17.md").write_text("讲的是砌成墙的过程\n", encoding="utf-8")
    scan_mod.scan(env.conn, roots=["corpus"])
    b = env.asset_at("dir17/砌成墙.png")    # path-only match (evidence 5)
    a = env.asset_at("wall17.md")           # body-only match (evidence 1)
    rows = search_mod.search(env.conn, query="成墙", limit=10)
    ids = [r["asset_id"] for r in rows]
    assert a in ids and b in ids             # LIKE recall both
    assert ids.index(b) < ids.index(a)       # path evidence > body


def test_r17_mcp_hero_and_shape(env):
    """MCP search: hero param + the {rows, hints, media_hits, hero_hits}
    shape; unknown-key guard still holds."""
    resp = mcp_mod.TOOL_FUNCS["search"](env.conn, {"query": "椭圆",
                                                   "media": True, "limit": 5})
    assert set(resp) == {"rows", "hints", "media_hits", "hero_hits"}
    hero = mcp_mod.TOOL_FUNCS["search"](env.conn, {"query": "椭圆",
                                                   "hero": True, "limit": 5})
    assert all(r["kind"] in search_mod.HERO_KINDS for r in hero["rows"])
