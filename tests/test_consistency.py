"""Cross-surface persistence, scan coverage and portable references."""
import json
import os
from contextlib import closing

import pytest

from asset_engine import cli, db, mcp, relations, scan, search, sheet


def call_tag(env, action):
    args = {"action": action, "ref": str(env.asset_at("a.png")), "tags": ["harborprobe"]}
    return mcp.handle_message(env.conn, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "tag", "arguments": args},
    })["result"]


@pytest.mark.parametrize("action", ["add", "remove"])
def test_mcp_tag_persists_index(env, action):
    path = str(env.tmp_path / "assets.db")
    aid = env.asset_at("a.png")
    if action == "remove":
        assert cli.main(["tag", "add", str(aid), "harborprobe", "--db", path]) == 0
    assert not call_tag(env, action).get("isError")
    with closing(db.connect(path)) as reader:
        for filters in ({"query": "harborprobe"}, {"tags": ["harborprobe"]}):
            ids = [r["asset_id"] for r in search.search(reader, **filters)]
            assert ids == ([aid] if action == "add" else [])


def test_failed_refresh_rolls_back(env, monkeypatch):
    def fail(*args):
        raise RuntimeError("refresh failed")

    monkeypatch.setattr(search, "refresh_fts", fail)
    assert call_tag(env, "add")["isError"]
    assert not env.conn.in_transaction
    assert not search.search(env.conn, tags=["harborprobe"])


def test_unavailable_root_recovers(env):
    moved = env.root.rename(env.tmp_path / "offline")
    try:
        report = scan.scan(env.conn)
        assert report["missing"] == 0
        assert report["incomplete_roots"] == ["corpus"]
        assert not env.conn.execute("SELECT 1 FROM locations WHERE note='gone'").fetchone()
    finally:
        moved.rename(env.root)
    assert not scan.scan(env.conn).get("incomplete_roots")
    (env.root / "draft_v1.md").unlink()
    assert scan.scan(env.conn)["missing"] == 1


def test_partial_walk_preserves_previous_state(env, monkeypatch):
    (env.root / "draft_v1.md").unlink()
    original = os.walk

    def partial(*args, **kwargs):
        kwargs["onerror"](PermissionError("unreadable subtree"))
        yield from original(*args, **kwargs)

    monkeypatch.setattr(os, "walk", partial)
    assert scan.scan(env.conn)["missing"] == 0


def test_reference_separators(env):
    aid = env.asset_at("book/fig/fig01.png")
    assert search.resolve_ref(env.conn, "book/fig/fig01.png") == aid
    other = search.resolve_ref(env.conn, r"book\fig\fig01.png")
    assert other == (aid if os.name == "nt" else None)


def test_sheet_label_width():
    font = sheet._label_font()
    label = sheet._fit_label("海港" * 30 + "_03.jpg", font, 100)
    assert font.getlength(label) <= 100
    assert label.endswith("_03.jpg")
    assert sheet._fit_label("a.jpg", font, 100) == "a.jpg"


def test_limited_scan_defers_missing(env):
    (env.root / "draft_v1.md").unlink()
    report = scan.scan(env.conn, limit=1)
    assert report["incomplete_roots"] == ["corpus"]
    assert report["missing"] == 0
    assert scan.scan(env.conn)["missing"] == 1


def test_offline_copy_does_not_hide_shared_asset(env):
    original = env.root / "draft_v1.md"
    aid = env.asset_at(original.name)
    second = env.tmp_path / "second"
    second.mkdir()
    (second / "copy.md").write_bytes(original.read_bytes())
    env.conn.execute("INSERT INTO roots(name, path, label) VALUES('second', ?, 'second')",
                     (str(second),))
    scan.scan(env.conn)
    moved = second.rename(env.tmp_path / "offline")
    original.unlink()
    report = scan.scan(env.conn)
    assert report["incomplete_roots"] == ["second"]
    assert report["missing"] == 1
    assert env.conn.execute("SELECT status FROM assets WHERE asset_id=?", (aid,)).fetchone()[0] == "ok"
    moved.rename(second)
    (second / "copy.md").unlink()
    scan.scan(env.conn)
    assert env.conn.execute("SELECT status FROM assets WHERE asset_id=?", (aid,)).fetchone()[0] == "missing"


def test_invalid_font_override(monkeypatch, tmp_path):
    monkeypatch.setenv("AE_SHEET_FONT", str(tmp_path / "absent.ttf"))
    with pytest.raises(ValueError, match="AE_SHEET_FONT"):
        sheet._label_font()


def test_stat_failure_does_not_mask_other_deletions(env, monkeypatch):
    blocked = str(env.root / "draft_v1.md")
    (env.root / "draft_v2.md").unlink()
    original = os.stat

    def selective_stat(path, *args, **kwargs):
        if str(path) == blocked:
            raise PermissionError("stat denied")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", selective_stat)
    report = scan.scan(env.conn)
    assert report["unreadable"] == 1
    assert not report.get("incomplete_roots")
    assert report["missing"] == 1
    assert env.conn.execute("SELECT note FROM locations WHERE path=?", (blocked,)).fetchone()[0] != "gone"


def test_json_scan_warns_on_stderr(env, capsys):
    assert cli.main(["scan", "--limit", "1", "--json", "--db", str(env.tmp_path / "assets.db")]) == 0
    result = capsys.readouterr()
    assert json.loads(result.out)["incomplete_roots"] == ["corpus"]
    assert "missing checks skipped for corpus" in result.err


def test_render_directory_and_orphan_report(env, capsys):
    path = env.book / "fig/media/videos/Scene/1080p60/Scene.mp4"
    aid = env.asset_at(path)
    # Require the scene grandparent to resolve the generator.
    renamed = path.with_name("output.mp4")
    env.conn.execute("UPDATE locations SET path=? WHERE asset_id=?", (str(renamed), aid))
    env.conn.commit()
    assert cli.main(["report", "orphans", "--json", "--db", str(env.tmp_path / "assets.db")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [r["path"] for r in report["render_orphans"]] == [str(renamed)]
    relations.infer_relations(env.conn)
    assert env.conn.execute(
        "SELECT 1 FROM relations WHERE src_id=? AND dst_id=? AND type='generated-by'",
        (aid, env.asset_at("book/scripts/scene.py")),
    ).fetchone()


def test_translation_directory_without_role(env):
    aid = env.asset_at("book/zh/ch01_zh.md")
    env.conn.execute("UPDATE work_parts SET role='supplement' WHERE asset_id=?", (aid,))
    relations.infer_relations(env.conn)
    assert env.conn.execute(
        "SELECT 1 FROM relations WHERE src_id=? AND dst_id=? AND type='translation-of'",
        (aid, env.asset_at("book/ch01.md")),
    ).fetchone()
