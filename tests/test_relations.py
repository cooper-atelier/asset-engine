import os

import pytest

from asset_engine import db as dbmod, relations as rel_mod


@pytest.fixture
def inferred(env):
    rel_mod.infer_relations(env.conn)
    return env


def rel_row(conn, src, dst, rtype):
    return conn.execute(
        "SELECT * FROM relations WHERE src_id=? AND dst_id=? AND type=?",
        (src, dst, rtype),
    ).fetchone()


def test_generated_by(inferred):
    conn = inferred.conn
    mp4 = inferred.asset_at("book/fig/media/videos/Scene/1080p60/Scene.mp4")
    py = inferred.asset_at("book/scripts/scene.py")
    r = rel_row(conn, mp4, py, "generated-by")
    assert r is not None
    assert r["source"] == "rule"
    assert "role:render" in [t["name"] for t in dbmod.tags_of(conn, mp4)]


def test_translation_of(inferred):
    conn = inferred.conn
    zh = inferred.asset_at("book/zh/ch01_zh.md")
    orig = inferred.asset_at("book/ch01.md")
    assert rel_row(conn, zh, orig, "translation-of") is not None


def test_version_of(inferred):
    conn = inferred.conn
    v1 = inferred.asset_at("draft_v1.md")
    v2 = inferred.asset_at("draft_v2.md")
    # src = newer, dst = older
    assert rel_row(conn, v2, v1, "version-of") is not None
    assert "value:superseded-candidate" in [t["name"] for t in dbmod.tags_of(conn, v1)]


def test_part_of(inferred):
    conn = inferred.conn
    ch01 = inferred.asset_at("book/ch01.md")
    rep = inferred.asset_at("book/Source.pdf")
    assert rel_row(conn, ch01, rep, "part-of") is not None


def test_work_parts_roles(inferred):
    conn = inferred.conn
    roles = {
        os.path.basename(p["path"]): p["role"]
        for p in conn.execute(
            """SELECT wp.role, l.path FROM work_parts wp
                 JOIN locations l ON l.asset_id=wp.asset_id AND l.is_primary=1
                WHERE wp.work_id=?""",
            (inferred.work_id,),
        )
    }
    assert roles["Source.pdf"] == "source"
    assert roles["ch01.md"] == "original_md"
    assert roles["ch01_zh.md"] == "translation"
    assert roles["fig01.png"] == "figure"
    assert roles["Scene.mp4"] == "render"
    assert roles["scene.py"] == "supplement"


def test_ocr_hint(inferred):
    conn = inferred.conn
    aid = inferred.asset_at("book/fig/scan01.png")
    assert "value:ocr-candidate" in [t["name"] for t in dbmod.tags_of(conn, aid)]


def test_manual_relation_wins(inferred):
    conn = inferred.conn
    mp4 = inferred.asset_at("book/fig/media/videos/Scene/1080p60/Scene.mp4")
    py = inferred.asset_at("book/scripts/scene.py")
    # manual re-write upgrades source; rule re-run must not downgrade
    rel_mod._write_relation(conn, mp4, py, "generated-by", "manual", "confirmed")
    conn.commit()
    rel_mod.infer_relations(conn, rule="generated-by")
    r = rel_row(conn, mp4, py, "generated-by")
    assert r["source"] == "manual"
    assert r["note"] == "confirmed"