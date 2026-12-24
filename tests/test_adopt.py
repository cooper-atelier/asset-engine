import json

from asset_engine import adopt, db as dbmod


def test_adopt_manifest_row(env):
    conn = env.conn
    aid = env.asset_at("book/fig/fig01.png")
    sha = conn.execute("SELECT sha256 FROM assets WHERE asset_id=?", (aid,)).fetchone()[0]
    row = {
        "id": "figures/geometry/2__book/fig01.png",
        "path": "library/figures/geometry/2__book/fig01.png",
        "archive_path": "corpus/book/fig/fig01.png",
        "source_path": "book/fig/fig01.png",
        "bytes": 68,
        "sha256": sha,
        "ext": ".png",
        "category": "figures",
        "kind": "image",
        "subtype": "book-figure",
        "topic": "geometry",
        "project": "2__book",
        "tags": ["figure", "geometry"],
        "styles": ["clean-math", "gothic"],
        "license": "own-generated",
        "publishable": True,
        "attribution_required": False,
        "credit": None,
        "width": 1,
        "height": 1,
    }
    mpath = env.tmp_path / "manifest.jsonl"
    mpath.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    result = adopt.adopt_manifest(conn, str(mpath))
    assert result["rows"] == 1
    assert result["matched"] == 1
    assert result["unmatched"] == 0

    a = conn.execute(
        "SELECT category, kind, subtype, topic, project, meta FROM assets WHERE asset_id=?",
        (aid,),
    ).fetchone()
    assert a["category"] == "figures"
    assert a["topic"] == "geometry"
    assert a["project"] == "2__book"
    meta = json.loads(a["meta"])
    assert meta["manifest_id"] == row["id"]

    rights = conn.execute("SELECT * FROM rights WHERE asset_id=?", (aid,)).fetchone()
    assert rights["license"] == "own-generated"
    assert rights["publishable"] == 1

    prov = conn.execute("SELECT * FROM provenance WHERE asset_id=?", (aid,)).fetchone()
    assert prov["harvested_by"] == "manifest"

    tags = {t["name"]: t for t in dbmod.tags_of(conn, aid)}
    assert "figure" in tags
    assert tags["figure"]["source"] == "manifest"
    assert "style:clean-math" in tags
    assert tags["style:clean-math"]["namespace"] == "style"


def test_adopt_manifest_idempotent(env):
    conn = env.conn
    aid = env.asset_at("book/fig/fig01.png")
    sha = conn.execute("SELECT sha256 FROM assets WHERE asset_id=?", (aid,)).fetchone()[0]
    row = {"id": "x.png", "path": "library/x.png", "sha256": sha,
           "tags": ["figure"], "styles": ["gothic"]}
    mpath = env.tmp_path / "m.jsonl"
    mpath.write_text(json.dumps(row) + "\n", encoding="utf-8")
    adopt.adopt_manifest(conn, str(mpath))
    adopt.adopt_manifest(conn, str(mpath))
    prov_n = conn.execute(
        "SELECT COUNT(*) FROM provenance WHERE asset_id=?", (aid,)
    ).fetchone()[0]
    assert prov_n == 1


def test_adopt_unmatched(env):
    mpath = env.tmp_path / "m2.jsonl"
    mpath.write_text(
        json.dumps({"id": "x", "path": "library/nope.png", "sha256": "f" * 64}) + "\n",
        encoding="utf-8",
    )
    result = adopt.adopt_manifest(env.conn, str(mpath))
    assert result["matched"] == 0
    assert result["unmatched"] == 1
    assert result["unmatched_samples"] == ["library/nope.png"]