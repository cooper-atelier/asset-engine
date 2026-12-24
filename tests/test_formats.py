"""Format registry tests (REVIEW appendices A + B).

A-1..A-8 coverage (shaders / strudel / tidal / ipynb / midi / svg dims /
gltf+obj / music-dir guard / subtypes / mime overrides), the B.4 consistency
guards, and the L2 drop-in loader.
"""

from __future__ import annotations

import json
import os
import pathlib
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

# ============================================================ round 7 (R6/R7)

# ------------------------------------------------------------ R7-1 render set

def test_render_exts_set():
    """R7-1: the render flag once covered the whole video group and silently
    widened RENDER_EXTS 4 -> 7 (.mkv/.avi/.m4v became render candidates).
    Pinned: promoting a container is a deliberate one-line change with this
    test updated in the same commit."""
    assert formats.RENDER_EXTS == (".gif", ".mov", ".mp4", ".webm")  # sorted


# ------------------------------------------------------------ R6-1 svg variants

def test_svg_dims_variants(tmp_path):
    cases = [
        ('<svg width="100%" height="100%" viewBox="0 0 300 150"><rect/></svg>',
         (300, 150)),  # % doesn't match -> viewBox fallback (old: 10x10)
        ('<svg width="240px" height="120px"><rect/></svg>', (240, 120)),  # old: 24x12
        ("<svg width='240' height='120'><rect/></svg>", (240, 120)),       # single quotes
        ('<svg width="240" height="120"><rect/></svg>', (240, 120)),       # double quotes
        ("<svg viewBox='0 0 320 200'><rect/></svg>", (320, 200)),          # vb single quotes
    ]
    for i, (svg, want) in enumerate(cases):
        p = tmp_path / f"v{i}.svg"
        p.write_text(svg, encoding="utf-8")
        got = extract_mod.svg_dims(str(p))
        assert (got.get("width"), got.get("height")) == want, (svg, got)


# ------------------------------------------------------------ R6-2 flac / R6-6 ogg

def _synthetic_flac(rate: int, total_samples: int, ch: int = 2, bps: int = 16) -> bytes:
    """fLaC + STREAMINFO(34). Payload bit layout (MSB-first):
    bits 80-99 rate(20) · 100-102 ch-1(3) · 103-107 bps-1(5) · 108-143
    total_samples(36) — i.e. si[10]=rate>>12, si[11]=(rate>>4)&0xFF,
    si[12]=(rate&0xF)<<4 | (ch-1)<<1 | (bps-1)>>4, si[13]=(bps-1&0xF)<<4 |
    ts>>32, si[14:18]=ts low 32."""
    si = bytearray(34)
    si[0:2] = (4096).to_bytes(2, "big")  # min block
    si[2:4] = (4096).to_bytes(2, "big")  # max block
    si[10] = (rate >> 12) & 0xFF
    si[11] = (rate >> 4) & 0xFF
    si[12] = ((rate & 0xF) << 4) | ((ch - 1) << 1) | ((bps - 1) >> 4)
    si[13] = ((bps - 1) & 0xF) << 4 | ((total_samples >> 32) & 0xF)
    si[14:18] = (total_samples & 0xFFFFFFFF).to_bytes(4, "big")
    # block header is 4 bytes: flags/type + 3-byte length (34)
    return b"fLaC" + bytes([0x00, 0x00, 0x00, 0x22]) + bytes(si)


def test_flac_duration_synthetic_and_real(tmp_path):
    p = tmp_path / "t.flac"
    p.write_bytes(_synthetic_flac(44100, 88200))
    assert extract_mod.flac_duration_ms(str(p)) == 2000
    # the old 28-bit read (si[10:14] >> 4) yields 7 ms on this exact stream
    fixture = os.path.join(os.path.dirname(__file__), "fixtures", "tone.flac")
    if os.path.exists(fixture):
        assert extract_mod.flac_duration_ms(fixture) == 2000


def _ogg_page(seq: int, granule: int, payload: bytes, ht: int = 0) -> bytes:
    nsegs = max(1, (len(payload) + 254) // 255)
    segs = [min(255, len(payload) - 255 * i) for i in range(nsegs)]
    return (b"OggS" + bytes([0, ht])
            + granule.to_bytes(8, "little", signed=True)
            + (1).to_bytes(4, "little") + seq.to_bytes(4, "little")
            + (0).to_bytes(4, "little")  # crc — the parser does not verify
            + bytes([nsegs]) + bytes(segs) + payload)


def test_ogg_duration_vorbis_synthetic(tmp_path):
    ident = (b"\x01vorbis" + (0).to_bytes(4, "little") + bytes([2])
             + (44100).to_bytes(4, "little") + bytes(14))  # exactly 30 bytes
    assert len(ident) == 30
    stream = _ogg_page(0, 0, ident) + _ogg_page(1, 88200, b"\x01" + bytes(20), ht=4)
    p = tmp_path / "t.ogg"
    p.write_bytes(stream)
    assert extract_mod.ogg_duration_ms(str(p)) == 2000


def test_ogg_duration_opus_synthetic(tmp_path):
    head = (b"OpusHead" + bytes([1, 2]) + (312).to_bytes(2, "little")
            + (48000).to_bytes(4, "little") + bytes(4))
    stream = _ogg_page(0, 0, head) + _ogg_page(1, 96312, b"\x01" + bytes(20), ht=4)
    p = tmp_path / "t.opus"
    p.write_bytes(stream)
    # (96312 - 312) / 48000 = 2.0 s exactly
    assert extract_mod.ogg_duration_ms(str(p)) == 2000


def test_ogg_duration_real_fixture():
    fixture = os.path.join(os.path.dirname(__file__), "fixtures", "tone.ogg")
    if os.path.exists(fixture):  # committed 2 s stereo vorbis (ffmpeg)
        d = extract_mod.ogg_duration_ms(fixture)
        assert d is not None and 1999 <= d <= 2002  # encoder granule padding


# ------------------------------------------------------------ R6-4 / R6-5

def test_ipynb_v3_and_yml_subtype(tmp_path):
    nb = {"worksheets": [{"cells": [{"source": ["v3 ", "cell"]},
                                    {"source": "more"}]}]}
    p = tmp_path / "v3.ipynb"
    p.write_text(json.dumps(nb), encoding="utf-8")
    assert extract_mod.ipynb_cells(str(p)) == {"text_body": "v3 cell\nmore"}
    assert formats.get(".yml").subtype == "yaml"
    assert formats.get(".yaml").subtype == "yaml"
    assert formats.get(".json").subtype == "json"


# ------------------------------------------------------------ R6-7 midi tempo map

def test_midi_tempo_map(tmp_path):
    def vlq(n: int) -> bytes:
        out = [n & 0x7F]
        n >>= 7
        while n:
            out.append((n & 0x7F) | 0x80)
            n >>= 7
        return bytes(reversed(out))

    track = (vlq(0) + b"\xff\x51\x03" + (500000).to_bytes(3, "big")
             + vlq(480) + b"\xff\x51\x03" + (250000).to_bytes(3, "big")
             + vlq(480) + b"\xff\x2f\x00")
    smf = (b"MThd" + (6).to_bytes(4, "big") + (0).to_bytes(2, "big")
           + (1).to_bytes(2, "big") + (480).to_bytes(2, "big")
           + b"MTrk" + len(track).to_bytes(4, "big") + track)
    p = tmp_path / "t.mid"
    p.write_bytes(smf)
    # 480 ticks @500000µs + 480 ticks @250000µs @480 dpi = 500 + 250 ms
    # (the old last-tempo estimate read 500)
    assert extract_mod.midi_smf(str(p))["duration_ms"] == 750


# ------------------------------------------------------------ R6-3 extractor errors

def test_extractor_error_recorded_and_cleared(env, tmp_path, monkeypatch):
    xyz = env.root / "thing.xyz"
    xyz.write_bytes(b"xyz\n")
    d = tmp_path / "fd"
    d.mkdir()
    (d / "boom.py").write_text(
        "from asset_engine import formats\n"
        "def boom(p):\n"
        "    raise ValueError('boom')\n"
        "formats.register_extractor('xyz_probe', boom)\n"
        "formats.register(['.xyz'], formats.Format(kind='3d', subtype='xyz', "
        "extractor='xyz_probe'))\n", encoding="utf-8")
    monkeypatch.setenv("AE_FORMATS_D", str(d))
    try:
        formats.load_dropins()
        scan_mod.scan(env.conn, roots=["corpus"])
        aid = env.asset_at("thing.xyz")
        meta = json.loads(env.conn.execute(
            "SELECT meta FROM assets WHERE asset_id=?", (aid,)).fetchone()[0] or "{}")
        assert "boom" in meta.get("extract", {}).get("error", "")
        # clean re-run (the --reextract path) clears the stale marker
        (d / "boom.py").write_text(
            "from asset_engine import formats\n"
            "formats.register_extractor('xyz_probe', lambda p: {'text_body': 'ok'})\n"
            "formats.register(['.xyz'], formats.Format(kind='3d', subtype='xyz', "
            "extractor='xyz_probe'))\n", encoding="utf-8")
        formats.load_dropins()  # re-registers the clean extractor
        extract_mod.extract_asset(env.conn, aid, str(xyz), ".xyz")
        meta = json.loads(env.conn.execute(
            "SELECT meta FROM assets WHERE asset_id=?", (aid,)).fetchone()[0] or "{}")
        assert "error" not in meta.get("extract", {})
    finally:
        formats.FORMATS.pop(".xyz", None)
        formats.EXTRACTORS.pop("xyz_probe", None)


# ------------------------------------------------------------ --reextract plumbing

def test_scan_reextract(env):
    s1 = scan_mod.scan(env.conn, roots=["corpus"])
    assert s1["reextracted"] == 0
    s2 = scan_mod.scan(env.conn, roots=["corpus"], reextract=True)
    assert s2["new"] == 0 and s2["unchanged"] == s1["unchanged"]
    assert s2["reextracted"] == s2["unchanged"]


def test_reextract_with_rehash(env):
    """R8-2: --rehash routes every file to the slow path (hit requires
    `not rehash`); the combo must still extract, not silently no-op."""
    scan_mod.scan(env.conn, roots=["corpus"])
    s = scan_mod.scan(env.conn, roots=["corpus"], rehash=True, reextract=True)
    assert s["reextracted"] == s["unchanged"] + s["updated"] + s["new"]


def test_registry_audio_extractors():
    """R8-1 guard: every registered audio ext with an extractor must have a
    wired fn in EXTRACTORS, and the real fixtures must yield durations
    through the registry (the round-5 opus test called the fn directly and
    missed the missing registration)."""
    fixtures = {
        ".flac": "tone.flac", ".ogg": "tone.ogg", ".opus": "tone.opus",
    }
    here = pathlib.Path(__file__).parent / "fixtures"
    for ext in (".flac", ".ogg", ".opus", ".mid", ".midi", ".mp3", ".wav", ".m4a", ".m4b"):
        fmt = formats.get(ext)
        assert fmt is not None and fmt.kind == "audio"
        if fmt.extractor:
            assert fmt.extractor in formats.EXTRACTORS, ext
    for ext, fname in fixtures.items():
        fn = formats.EXTRACTORS[formats.get(ext).extractor]
        out = fn(str(here / fname))
        assert out.get("duration_ms") and 1900 <= out["duration_ms"] <= 2100, (ext, out)
