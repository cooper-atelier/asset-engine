"""tests/test_doc_counts.py — the metadata-drift gate.

Counts that live in prose go stale silently (the GitHub description said
"15 MCP tools" long after the 18th landed; "~8k lines" survived two
rounds). This test counts the surface FROM CODE and compares:

1. every "N tools"/"N MCP tools" mention in README/AGENTS/contract;
2. the README's MCP tool-name list against ``mcp._TOOLS``;
3. every ``ae <cmd>`` token in the skill docs is a real subcommand.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _subcommands() -> set[str]:
    p = None
    from asset_engine import cli
    p = cli.build_parser()
    names: set[str] = set()
    for act in p._actions:
        if isinstance(act, argparse._SubParsersAction):
            names |= set(act.choices)
    return names


def _tool_names() -> set[str]:
    from asset_engine import mcp
    return {t["name"] for t in mcp._TOOLS}


def test_tool_count_mentions():
    n = len(_tool_names())
    pats = [
        (ROOT / "README.md", re.compile(r"\*\*MCP\*\* \((\d+) tools")),
        (ROOT / "README.md", re.compile(r"\| (\d+) MCP tools")),
        (ROOT / "AGENTS.md", re.compile(r"stdio, no SDK; (\d+) tools")),
        (ROOT / "skill/asset-engine/references/contract.md",
         re.compile(r"^(\d+) tools: ", re.M)),
    ]
    for path, pat in pats:
        m = pat.search(path.read_text())
        assert m, f"{path.name}: no tool-count mention for {pat.pattern!r}"
        assert int(m.group(1)) == n, \
            f"{path.name}: says {m.group(1)} tools, code has {n}"


def test_readme_tool_list():
    text = (ROOT / "README.md").read_text()
    m = re.search(r"\*\*MCP\*\* \(\d+ tools:(.*?)\):\n", text, re.S)
    assert m, "README: the MCP tool list is gone"
    listed = {w.strip(" `") for w in m.group(1).replace("\n", " ").split("/")}
    listed.discard("")
    assert listed == _tool_names(), \
        f"README list drift: {sorted(listed ^ _tool_names())}"


def test_skill_docs_commands_exist():
    cmds = _subcommands()
    bad: list[str] = []
    for rel in ("skill/asset-engine/SKILL.md",
                "skill/asset-engine/references/commands.md",
                "skill/asset-engine/references/contract.md"):
        text = (ROOT / rel).read_text()
        for tok in set(re.findall(r"\bae ([a-z][a-z-]*)\b", text)):
            if tok not in cmds and tok not in ("ae",):
                bad.append(f"{rel}: ae {tok}")
    assert not bad, "unknown subcommands: " + ", ".join(sorted(bad))