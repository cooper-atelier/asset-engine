"""Fixture corpus: a generic book tree under a root named 'corpus'.

    <root>/book/Source.pdf            source ebook
    <root>/book/ch01.md               chapter md (contains 椭圆)
    <root>/book/zh/ch01_zh.md         translation
    <root>/book/fig/fig01.png         1x1 PNG
    <root>/book/fig/scan01.png        1x1 PNG (OCR-candidate basename)
    <root>/book/fig/media/videos/Scene/1080p60/Scene.mp4   ftyp+moov/mvhd, 2500 ms
    <root>/book/scripts/scene.py      imports manim
    <root>/a.png + <root>/hard/a.png  hardlink pair (os.link)
    <root>/draft_v1.md / draft_v2.md  version pair (v1 older mtime)

The book dir gets a work + convention-filled work_parts (adopt module).
"""

from __future__ import annotations

import os
import struct
from types import SimpleNamespace

import pytest
from PIL import Image

from asset_engine import adopt, db as dbmod, scan as scan_mod


@pytest.fixture(scope="session", autouse=True)
def _isolate_config(tmp_path_factory):
    """No test may write the REAL ~/.config/asset-engine/config.
    Two init tests persisted pytest temp paths there — every command on
    the machine then warned + carried `warnings` in its JSON, and a
    temp db WITH assets would silently win resolution (the round-6
    wrong-DB class). XDG_CONFIG_HOME is read at call time by
    rules.config_dir(), so a session-level env set is enough."""
    cfg = tmp_path_factory.mktemp("xdg")
    old = os.environ.get("XDG_CONFIG_HOME")
    os.environ["XDG_CONFIG_HOME"] = str(cfg)
    yield cfg
    if old is None:
        os.environ.pop("XDG_CONFIG_HOME", None)
    else:
        os.environ["XDG_CONFIG_HOME"] = old


def make_png_1x1(path, color=(10, 20, 30)) -> None:
    Image.new("RGB", (1, 1), color).save(path, "PNG")


def make_mp4(path, timescale: int = 1000, duration: int = 2500) -> None:
    def box(btype: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", 8 + len(payload)) + btype + payload

    ftyp = box(b"ftyp", b"isom" + struct.pack(">I", 0x200) + b"isomiso2")
    # mvhd v0: version(1)+flags(3)+ctime(4)+mtime(4)+timescale(4)+duration(4)
    mvhd = box(
        b"mvhd",
        struct.pack(">B3sIIII", 0, b"\x00\x00\x00", 0, 0, timescale, duration),
    )
    moov = box(b"moov", mvhd)
    with open(path, "wb") as f:
        f.write(ftyp + moov)


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "corpus"
    book = root / "book"
    (book / "zh").mkdir(parents=True)
    (book / "fig" / "media" / "videos" / "Scene" / "1080p60").mkdir(parents=True)
    (book / "scripts").mkdir(parents=True)
    (root / "hard").mkdir()

    (book / "Source.pdf").write_bytes(b"%PDF-1.4\n% fixture source book\n%%EOF\n")
    (book / "ch01.md").write_text("# 椭圆\n\n椭圆曲线的一章。\n", encoding="utf-8")
    (book / "zh" / "ch01_zh.md").write_text("# 椭圆\n\n椭圆的中文翻译章。\n", encoding="utf-8")
    make_png_1x1(book / "fig" / "fig01.png", (10, 20, 30))
    make_png_1x1(book / "fig" / "scan01.png", (40, 50, 60))
    make_mp4(book / "fig" / "media" / "videos" / "Scene" / "1080p60" / "Scene.mp4")
    (book / "scripts" / "scene.py").write_text(
        "from manim import *\n\n\nclass Scene(MovingCameraScene):\n    pass\n",
        encoding="utf-8",
    )
    make_png_1x1(root / "a.png", (70, 80, 90))
    os.link(root / "a.png", root / "hard" / "a.png")
    (root / "draft_v1.md").write_text("draft one\n", encoding="utf-8")
    (root / "draft_v2.md").write_text("draft two\n", encoding="utf-8")
    os.utime(root / "draft_v1.md", ns=(0, 1_700_000_000 * 10**9))
    os.utime(root / "draft_v2.md", ns=(0, 1_700_000_001 * 10**9))

    conn = dbmod.init_db(tmp_path / "assets.db")
    rid = conn.execute(
        "INSERT INTO roots(name, path, label) VALUES('corpus', ?, ?)", (str(root), str(root))
    ).lastrowid
    conn.commit()
    summary = scan_mod.scan(conn)

    work_id = conn.execute(
        "INSERT INTO works(title, kind, dir, root_id) VALUES('book', 'book', ?, ?)",
        (str(book), rid),
    ).lastrowid
    conn.commit()
    parts = adopt.fill_parts_by_convention(conn, work_id, rid, "book")
    conn.commit()

    e = SimpleNamespace(
        conn=conn, root=root, book=book, work_id=work_id, root_id=rid,
        summary=summary, parts=parts, tmp_path=tmp_path,
    )

    def asset_at(relpath: str) -> int:
        r = conn.execute(
            "SELECT asset_id FROM locations WHERE path=?", (str(root / relpath),)
        ).fetchone()
        assert r is not None, f"no asset at {relpath}"
        return r["asset_id"]

    e.asset_at = asset_at
    return e