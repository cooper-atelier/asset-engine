from asset_engine import scan as scan_mod


def test_hardlink_pair_one_asset_two_locations(env):
    conn = env.conn
    a1 = env.asset_at("a.png")
    a2 = env.asset_at("hard/a.png")
    assert a1 == a2
    rows = conn.execute("SELECT path FROM locations WHERE asset_id=?", (a1,)).fetchall()
    assert len(rows) == 2
    # 11 files, hardlink pair merged -> 10 assets
    assert conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 10


def test_mp4_duration(env):
    aid = env.asset_at("book/fig/media/videos/Scene/1080p60/Scene.mp4")
    r = env.conn.execute(
        "SELECT duration_ms, ext FROM assets WHERE asset_id=?", (aid,)
    ).fetchone()
    assert r["duration_ms"] == 2500
    assert r["ext"] == ".mp4"


def test_image_dims(env):
    aid = env.asset_at("book/fig/fig01.png")
    r = env.conn.execute(
        "SELECT width, height, mime FROM assets WHERE asset_id=?", (aid,)
    ).fetchone()
    assert (r["width"], r["height"]) == (1, 1)
    assert r["mime"] == "image/png"


def test_first_scan_summary(env):
    s = env.summary
    assert s["scanned"] == 11
    assert s["hashed"] == 11
    assert s["new"] == 10
    assert s["missing"] == 0


def test_rescan_no_rehash(env):
    s2 = scan_mod.scan(env.conn)
    assert s2["scanned"] == 11
    assert s2["hashed"] == 0
    assert s2["new"] == 0
    assert s2["unchanged"] == 11