import json
from pathlib import Path

import pytest

from asset_engine import db as dbmod, optimize as optimize_mod, relations as rel_mod


@pytest.fixture
def inferred(env):
    rel_mod.infer_relations(env.conn)
    return env


def test_report_counts(inferred):
    rep = optimize_mod.optimize_report(inferred.conn)
    br = rep["by_rule"]
    assert br["render-generated"]["count"] == 1
    assert br["render-generated"]["proposals"] == 3  # tag + lifecycle + quarantine
    assert br["version-supersede"]["count"] == 1
    assert br["version-supersede"]["proposals"] == 2
    assert br["ocr-noise"]["count"] == 1
    assert br["ocr-noise"]["proposals"] == 2  # tag + quarantine
    assert br["generator-keep"]["count"] == 1
    assert br["generator-keep"]["proposals"] == 2
    assert br["unlocated-source"]["count"] == 0
    assert br["unlocated-source"]["works_without_source"] == []
    assert rep["run_id"] >= 1
    assert rep["totals"]["proposals"] == 9


def test_apply_render_generated(inferred):
    conn = inferred.conn
    rep = optimize_mod.optimize_report(
        conn, rules=["render-generated", "version-supersede"]
    )
    res = optimize_mod.optimize_apply(
        conn, rep["run_id"], rules=["render-generated"], decided_by="test"
    )
    assert res["applied"] == 2  # tag + lifecycle
    mp4 = inferred.asset_at("book/fig/media/videos/Scene/1080p60/Scene.mp4")
    a = conn.execute("SELECT lifecycle FROM assets WHERE asset_id=?", (mp4,)).fetchone()
    assert a["lifecycle"] == "generated"
    assert "role:render" in [t["name"] for t in dbmod.tags_of(conn, mp4)]
    # version-supersede proposals + the deferred render-generated quarantine
    # stay proposed; file untouched
    v1 = inferred.asset_at("draft_v1.md")
    assert (
        conn.execute("SELECT lifecycle FROM assets WHERE asset_id=?", (v1,)).fetchone()[0]
        == "active"
    )
    n = conn.execute(
        "SELECT COUNT(*) FROM optimize_proposals WHERE state='proposed'"
    ).fetchone()[0]
    assert n == 3


def test_quarantine_moves_file(inferred):
    conn = inferred.conn
    rep = optimize_mod.optimize_report(conn, rules=["render-generated"])
    mp4 = inferred.asset_at("book/fig/media/videos/Scene/1080p60/Scene.mp4")
    mp4_path = str(inferred.root / "book/fig/media/videos/Scene/1080p60/Scene.mp4")
    conn.execute(
        """INSERT INTO optimize_proposals(run_id, asset_id, rule, action, payload)
           VALUES(?,?,?,?,?)""",
        (
            rep["run_id"], mp4, "test-quarantine", "quarantine",
            json.dumps({"location_path": mp4_path}),
        ),
    )
    conn.commit()
    qdir = inferred.tmp_path / "quarantine"
    res = optimize_mod.optimize_apply(
        conn, rep["run_id"], rules=["test-quarantine"], actions=["quarantine"],
        quarantine_dir=str(qdir), decided_by="test",
    )
    assert res["applied"] == 1
    dest = qdir / "corpus" / "book/fig/media/videos/Scene/1080p60/Scene.mp4"
    assert dest.exists()
    assert not Path(mp4_path).exists()
    loc = conn.execute(
        "SELECT path, note FROM locations WHERE asset_id=?", (mp4,)
    ).fetchone()
    assert loc["path"] == str(dest)
    assert loc["note"] == "quarantined"
    assert (
        conn.execute("SELECT lifecycle FROM assets WHERE asset_id=?", (mp4,)).fetchone()[0]
        == "quarantined"
    )