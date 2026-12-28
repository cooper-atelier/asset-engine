"""tests/test_profile.py — profile.toml externalization.

The corpus-shaped rule sets (TOPIC_RULES's medieval/gothic keywords,
the fig/zh/media dir conventions, the hero kinds) ship as the DEFAULT
profile; a profile.toml EXTENDS them. The zero-cost half: doctor /
report synonyms surface the vocabulary with 0 hits in THIS db.
"""

from __future__ import annotations

import json
import os

import pytest
from PIL import Image

from asset_engine import cli as cli_mod
from asset_engine import rules as rules_mod
from asset_engine import scan as scan_mod


@pytest.fixture(autouse=True)
def _reset_profile():
    yield
    rules_mod.set_profile(None)   # module-level cache — never leak


def test_profile_topics_dirs_hero(env, tmp_path):
    prof = tmp_path / "profile.toml"
    prof.write_text(
        '[topics]\nbooks = "Source|source"\n\n'
        '[dirs]\nfigures = ["plates"]\n\n'
        '[hero]\nkinds = ["animation"]\n', encoding="utf-8")
    rules_mod.set_profile(str(prof))
    assert rules_mod.profile_path() == str(prof)
    assert any(name == "books" for name, _ in rules_mod.topic_rules())
    assert "animation" in rules_mod.hero_kinds()
    assert "plates" in rules_mod.figure_dirs()
    assert "fig" in rules_mod.figure_dirs()          # built-ins survive

    (env.root / "plates").mkdir()
    Image.new("RGB", (1, 1), (5, 5, 5)).save(env.root / "plates" / "source_plate.png")
    scan_mod.scan(env.conn, roots=["corpus"])
    aid = env.asset_at("plates/source_plate.png")
    row = env.conn.execute(
        "SELECT category, topic FROM assets WHERE asset_id=?", (aid,)).fetchone()
    assert row["category"] == "figures"     # profile [dirs]
    assert row["topic"] == "books"          # profile [topics]


def test_profile_schema_errors(env, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("[topics]\ngeometry = 42\n", encoding="utf-8")
    rules_mod.set_profile(str(bad))
    with pytest.raises(ValueError) as ei:
        rules_mod.profile()
    assert "bad.toml" in str(ei.value) and "[topics] 'geometry'" in str(ei.value)

    unk = tmp_path / "unk.toml"
    unk.write_text("[nonsense]\nx = 1\n", encoding="utf-8")
    rules_mod.set_profile(str(unk))
    with pytest.raises(ValueError, match="unknown section"):
        rules_mod.profile()

    dect = tmp_path / "broken.toml"
    dect.write_text("[topics\ngeomet = 1\n", encoding="utf-8")
    rules_mod.set_profile(str(dect))
    with pytest.raises(ValueError) as ei:
        rules_mod.profile()
    assert "broken.toml" in str(ei.value) and "line" in str(ei.value)

    rules_mod.set_profile(str(tmp_path / "missing.toml"))
    with pytest.raises(ValueError, match="does not exist"):
        rules_mod.profile()


def test_cli_profile_flag_and_env(env, tmp_path, capsys):
    prof = tmp_path / "profile.toml"
    prof.write_text('[hero]\nkinds = ["animation"]\n', encoding="utf-8")
    dbp = str(env.tmp_path / "assets.db")
    assert cli_mod.main(["--profile", str(prof), "doctor", "--json",
                         "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["vocabulary"]["profile"] == str(prof)
    assert rules_mod.profile_path() == str(prof)

    # AE_PROFILE picks it up when the flag is absent
    rules_mod.set_profile(None)
    import os
    os.environ["AE_PROFILE"] = str(prof)
    try:
        assert cli_mod.main(["doctor", "--json", "--db", dbp]) == 0
        capsys.readouterr()
        assert rules_mod.profile_path() == str(prof)
    finally:
        del os.environ["AE_PROFILE"]


def test_doctor_vocabulary(env, capsys):
    """doctor carries the zero-hit report — the same count
    `report synonyms` uses (shared implementation)."""
    dbp = str(env.tmp_path / "assets.db")
    assert cli_mod.main(["doctor", "--json", "--db", dbp]) == 0
    v = json.loads(capsys.readouterr().out)["vocabulary"]
    assert v["terms_total"] > 0
    assert v["topics_total"] >= 11
    assert isinstance(v["zero_topics"], list)
    # "notre dame" (巴黎圣母院's synonym) has 0 hits in the fixture
    assert "notre dame" in v["dead_terms"]

def test_read_command_fails_fast_on_broken_profile(env, tmp_path):
    """A broken --profile must fail EVERY command: search/facets/sheet
    never load the topic rules lazily, so without eager validation in
    main() they silently ran the built-ins."""
    bad = tmp_path / "broken.toml"
    bad.write_text('[topics]\n"broken = [\n', encoding="utf-8")   # unterminated
    dbp = str(env.tmp_path / "assets.db")
    rc = cli_mod.main(["--profile", str(bad), "search", "--query", "seal",
                       "--db", dbp])
    assert rc == 2


def test_doctor_reports_profile_state(env, capsys, tmp_path):
    """doctor answers "which profile am I in" — and REPORTS a broken one
    (doctor is exempt from the eager fail-fast so it can label it)."""
    dbp = str(env.tmp_path / "assets.db")
    assert cli_mod.main(["doctor", "--json", "--db", dbp]) == 0
    p = json.loads(capsys.readouterr().out)["profile"]
    assert p == {"path": None, "source": None, "valid": None}

    good = tmp_path / "good.toml"
    good.write_text('[topics]\ngeometry = "椭圆|几何"\n', encoding="utf-8")
    os.environ["AE_PROFILE"] = str(good)
    try:
        assert cli_mod.main(["doctor", "--json", "--db", dbp]) == 0
    finally:
        del os.environ["AE_PROFILE"]
    p = json.loads(capsys.readouterr().out)["profile"]
    assert p == {"path": str(good), "source": "AE_PROFILE", "valid": True}

    bad = tmp_path / "broken.toml"
    bad.write_text('[topics]\n"broken = [\n', encoding="utf-8")
    os.environ["AE_PROFILE"] = str(bad)
    try:
        assert cli_mod.main(["doctor", "--json", "--db", dbp]) == 0
    finally:
        del os.environ["AE_PROFILE"]
    out = json.loads(capsys.readouterr().out)
    p = out["profile"]
    assert p["valid"] is False and "broken.toml" in p["error"]
    assert p["source"] == "AE_PROFILE"
    assert out["vocabulary"] == {"error": "profile failed to load"}
