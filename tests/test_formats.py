"""Format registry tests (REVIEW appendices A + B).

A-1..A-8 coverage (shaders / strudel / tidal / ipynb / midi / svg dims /
gltf+obj / music-dir guard / subtypes / mime overrides), the B.4 consistency
guards, and the L2 drop-in loader.
"""

from __future__ import annotations

import json
import os
import random
import struct

from asset_engine import cli as cli_mod
from asset_engine import extract as extract_mod
from asset_engine import formats
from asset_engine import rules as rules_mod
from asset_engine import scan as scan_mod
from asset_engine import search as search_mod


def _db(env) -> str:
    return str(env.tmp_path / "assets.db")


# ------------------------------------------------------------ B.4 guards

def test_registry_guards():
    # guard 1: well-formed entries
    for e, f in formats.FORMATS.items():
        assert e.startswith(".") and e == e.lower(), e
        assert f.kind and f.subtype, e
    # guard 2: every derived set comes from the registry (single source)
    assert rules_mod.CODE_EXTS == extract_mod.CODE_EXTS
    assert rules_mod.CODE_EXTS == formats.ext_set(lambda f: f.kind == "code")
    assert rules_mod.KIND_BY_EXT == {e: f.kind for e, f in formats.FORMATS.items()}
    assert extract_mod.TEXT_EXTS == formats.ext_set(lambda f: f.text)
    assert extract_mod.MARKUP_EXTS == formats.ext_set(lambda f: f.markup)
    # guard 4: registered formats never fall through to the bare-ext subtype
    for e, f in formats.FORMATS.items():
        _cat, sub = rules_mod.category_for("root", "x" + e, e)
        assert sub, e
        if f.kind in ("code", "3d"):
            assert sub == f.subtype, e


def test_kind_by_ext():
    assert rules_mod.kind_for_ext(".frag") == "code"      # A-4
    assert rules_mod.kind_for_ext(".gltf") == "3d"        # A-5
    assert rules_mod.kind_for_ext(".ipynb") == "code"
    assert rules_mod.kind_for_ext(".strudel") == "code"
    assert rules_mod.kind_for_ext(".webp") == "image"
    assert rules_mod.kind_for_ext(".pdf") == "doc"


def test_text_exts_get_texts(env):
    # B.4 guard 3: every text=True format yields a texts row after extract
    conn = env.conn
    toks = []
    for i, ext in enumerate(sorted(formats.ext_set(lambda f: f.text))):
        p = env.root / f"probe{i}{ext}"
        p.write_text(f"probe token {i} body\n", encoding="utf-8")
        toks.append(p)
    scan_mod.scan(conn, roots=["corpus"])
    conn.commit()
    missing = []
    for p in toks:
        r = conn.execute(
            """SELECT 1 FROM texts t JOIN locations l ON l.asset_id=t.asset_id
                WHERE l.path=?""", (str(p),)).fetchone()
        if r is None:
            missing.append(p.name)
    assert not missing, missing


# ------------------------------------------------------------ A-2 ipynb

def test_ipynb(env):
    conn = env.conn
    nb = {"cells": [{"source": ["# elliptic_curve\n", "notes line two\n"]}]}
    (env.root / "nb.ipynb").write_text(json.dumps(nb), encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    aid = env.asset_at("nb.ipynb")
    row = conn.execute("SELECT kind, category, subtype FROM assets WHERE asset_id=?",
                       (aid,)).fetchone()
    assert row["kind"] == "code" and row["subtype"] == "notebook"
    hits = search_mod.search(conn, query="elliptic_curve", limit=5)
    assert any(h["asset_id"] == aid for h in hits)


# ------------------------------------------------------------ A-6 midi

def _smf() -> bytes:
    """One-track SMF: track name + tempo + one note + end (division 480)."""
    def vlq(n: int) -> bytes:
        out = [n & 0x7F]
        n >>= 7
        while n:
            out.insert(0, (n & 0x7F) | 0x80)
            n >>= 7
        return bytes(out)

    track = b""
    track += vlq(0) + b"\xFF\x03" + bytes([len("Grand Piano")]) + b"Grand Piano"
    track += vlq(0) + b"\xFF\x51\x03" + struct.pack(">I", 500_000)[1:]
    track += vlq(0) + b"\x90\x3C\x64"          # note on
    track += vlq(96) + b"\x80\x3C\x40"         # note off after 96 ticks
    track += vlq(0) + b"\xFF\x2F\x00"          # end of track
    hdr = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480)
    trk = b"MTrk" + struct.pack(">I", len(track)) + track
    return hdr + trk


def test_midi(env):
    conn = env.conn
    (env.root / "song.mid").write_bytes(_smf())
    scan_mod.scan(conn, roots=["corpus"])
    aid = env.asset_at("song.mid")
    row = conn.execute("SELECT duration_ms, kind, category, subtype FROM assets "
                       "WHERE asset_id=?", (aid,)).fetchone()
    assert row["duration_ms"] == 100           # 96 ticks @ 480 division, 500us/q
    assert (row["kind"], row["category"], row["subtype"]) == ("audio", "music", "midi")
    t = conn.execute("SELECT body FROM texts WHERE asset_id=?", (aid,)).fetchone()
    assert t and "Grand Piano" in t["body"]
    hits = search_mod.search(conn, query="Grand Piano", limit=5)
    assert any(h["asset_id"] == aid for h in hits)


# ------------------------------------------------------------ A-1 svg dims

def test_svg_dims(env):
    conn = env.conn
    (env.root / "wh.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="120">'
        "<rect/></svg>", encoding="utf-8")
    (env.root / "vb.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50">'
        "<rect/></svg>", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    r = conn.execute("SELECT width, height FROM assets a JOIN locations l "
                     "ON l.asset_id=a.asset_id WHERE l.path LIKE '%wh.svg'").fetchone()
    assert (r["width"], r["height"]) == (240, 120)
    r = conn.execute("SELECT width, height FROM assets a JOIN locations l "
                     "ON l.asset_id=a.asset_id WHERE l.path LIKE '%vb.svg'").fetchone()
    assert (r["width"], r["height"]) == (100, 50)


# ------------------------------------------------------------ A-5 gltf/obj

def test_gltf_obj(env):
    conn = env.conn
    (env.root / "model.gltf").write_text(
        json.dumps({"nodes": [{"name": "EllipticTorus"}]}), encoding="utf-8")
    (env.root / "model.obj").write_text("o TorusKnot\nv 0 0 0\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    aid = env.asset_at("model.gltf")
    assert conn.execute("SELECT kind FROM assets WHERE asset_id=?", (aid,)).fetchone()["kind"] == "3d"
    hits = search_mod.search(conn, query="EllipticTorus", limit=5)
    assert any(h["asset_id"] == aid for h in hits)
    aid2 = env.asset_at("model.obj")
    hits = search_mod.search(conn, query="TorusKnot", limit=5)
    assert any(h["asset_id"] == aid2 for h in hits)


# ------------------------------------------------------------ A-3 music/ guard

def _png_bytes(rgb):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), rgb).save(buf, format="PNG")
    return buf.getvalue()


def test_music_dir_guard(env):
    conn = env.conn
    mdir = env.root / "music"
    mdir.mkdir()
    (mdir / "cover.png").write_bytes(_png_bytes((1, 2, 3)))
    (mdir / "notebook.ipynb").write_text(
        json.dumps({"cells": [{"source": ["x\n"]}]}), encoding="utf-8")
    (mdir / "groove.strudel").write_text("s('bd*4')\n", encoding="utf-8")
    (mdir / "song.mp3").write_bytes(b"\xFF\xFB\x90\x00" + b"\x00" * 64)
    scan_mod.scan(conn, roots=["corpus"])

    def facets(rel):
        r = conn.execute(
            "SELECT a.kind, a.category, a.subtype FROM assets a "
            "JOIN locations l ON l.asset_id=a.asset_id WHERE l.path LIKE ?",
            ("%" + rel,)).fetchone()
        return (r["kind"], r["category"], r["subtype"])

    assert facets("cover.png") == ("image", "images", "figure")       # not music/midi
    assert facets("notebook.ipynb") == ("code", "code_examples", "notebook")
    assert facets("groove.strudel") == ("code", "music", "strudel")
    assert facets("song.mp3") == ("audio", "music", "mp3")


# ------------------------------------------------------------ A-4/A-8 shaders, subtypes, mime

def test_shader_and_mime(env):
    conn = env.conn
    (env.root / "plasma.frag").write_text(
        "void main() { gl_FragColor = vec4(fbm(uv)); }\n", encoding="utf-8")
    (env.root / "scene.ts").write_text(
        "export function getShaderTimeline() { return uTime; }\n", encoding="utf-8")
    scan_mod.scan(conn, roots=["corpus"])
    aid = env.asset_at("plasma.frag")
    row = conn.execute("SELECT kind, category, subtype FROM assets WHERE asset_id=?",
                       (aid,)).fetchone()
    assert (row["kind"], row["category"], row["subtype"]) == ("code", "code_examples", "shader")
    hits = search_mod.search(conn, query="fbm", limit=5)
    assert any(h["asset_id"] == aid for h in hits)
    aid2 = env.asset_at("scene.ts")
    mime = conn.execute("SELECT mime FROM assets WHERE asset_id=?", (aid2,)).fetchone()["mime"]
    assert mime == "text/plain"  # not mimetypes' video/mp2t (A-8)


# ------------------------------------------------------------ B.3 L2 drop-ins

def test_dropin_loader(tmp_path, monkeypatch):
    d = tmp_path / "formats.d"
    d.mkdir()
    (d / "good.py").write_text(
        "from asset_engine import formats\n"
        "formats.register_extractor('xyz_probe', lambda p: {'text_body': 'x'})\n"
        "formats.register(['.xyz'], formats.Format(kind='3d', subtype='xyz', "
        "extractor='xyz_probe'))\n", encoding="utf-8")
    (d / "bad.py").write_text("this is not python(((\n", encoding="utf-8")
    monkeypatch.setenv("AE_FORMATS_D", str(d))
    try:
        loaded = formats.load_dropins()
        assert loaded == ["good.py"]  # broken module isolated
        f = formats.get(".xyz")
        assert f is not None and f.kind == "3d" and f.extractor == "xyz_probe"
        # pure fn: tolerates a nonexistent path, returns its dict, no DB touch
        assert formats.EXTRACTORS["xyz_probe"]("/nonexistent") == {"text_body": "x"}
    finally:
        formats.FORMATS.pop(".xyz", None)
        formats.EXTRACTORS.pop("xyz_probe", None)