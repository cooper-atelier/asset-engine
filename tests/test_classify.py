def facets(env, relpath):
    aid = env.asset_at(relpath)
    r = env.conn.execute(
        "SELECT category, kind, subtype, topic, project FROM assets WHERE asset_id=?",
        (aid,),
    ).fetchone()
    return dict(r)


def test_fig_tree(env):
    f = facets(env, "book/fig/fig01.png")
    assert f["category"] == "figures"
    assert f["kind"] == "image"
    assert f["project"] == "book"


def test_render_cache(env):
    f = facets(env, "book/fig/media/videos/Scene/1080p60/Scene.mp4")
    assert f["category"] == "animations"
    assert f["subtype"] == "render"
    assert f["kind"] == "video"


def test_translation(env):
    f = facets(env, "book/zh/ch01_zh.md")
    assert f["category"] == "docs"
    assert f["subtype"] == "translation"


def test_source_book_and_docs(env):
    f = facets(env, "book/Source.pdf")
    assert (f["category"], f["subtype"]) == ("docs", "source-book")
    f = facets(env, "book/ch01.md")
    assert f["category"] == "docs"


def test_manim_scene(env):
    f = facets(env, "book/scripts/scene.py")
    assert f["category"] == "code_examples"
    assert f["subtype"] == "manim-scene"


def test_root_image(env):
    # a.png shares its asset with hard/a.png (hardlink); the facet comes from
    # whichever location classifies first with a non-NULL value.
    f = facets(env, "a.png")
    assert f["category"] == "images"


def test_root_level_project_none(env):
    f = facets(env, "draft_v1.md")
    assert f["category"] == "docs"
    assert f["project"] is None