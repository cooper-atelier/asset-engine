"""tests/test_layering.py — the import-direction rule.

cli.py and mcp.py are SURFACES (argparse / JSON-RPC); the payload
builders live in service.py. The rule the AST enforces: **mcp.py never
imports the cli** — no `from . import cli`, no lazy `from . import cli
as cli_mod`, no `cli_mod._whatever` attribute. (cli→mcp at dispatch
time is the allowed direction: the server is a subcommand.) A layering
slip is silent — it only shows when the server runs without the cli's
globals — so it gets a test, not a convention.
"""

from __future__ import annotations

import ast
from pathlib import Path

MCP = Path(__file__).resolve().parent.parent / "asset_engine" / "mcp.py"


def _tree():
    return ast.parse(MCP.read_text(encoding="utf-8"))


def test_no_cli_import():
    bad = []
    for node in ast.walk(_tree()):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.endswith(".cli") or a.name == "cli":
                    bad.append(f"line {node.lineno}: import {a.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.module == "cli" or (node.module or "").endswith(".cli"):
                bad.append(f"line {node.lineno}: from {node.module} import …")
            for a in node.names:
                if a.name == "cli":
                    bad.append(f"line {node.lineno}: from {node.module} "
                               f"import cli")
    assert not bad, "mcp.py imports the cli: " + "; ".join(bad)


def test_no_cli_attribute_access():
    # A local alias (``from . import cli as cli_mod``) binds a Name;
    # collect the bound aliases and reject attribute access through them
    tree = _tree()
    cli_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("cli"):
            for a in node.names:
                cli_names.add(a.asname or a.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.endswith(".cli") or a.name == "cli":
                    cli_names.add(a.asname or a.name.split(".")[-1])
    bad = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id in cli_names):
            bad.append(f"line {node.lineno}: {node.value.id}.{node.attr}")
    assert not bad, "mcp.py reaches through the cli: " + "; ".join(bad)


def test_service_has_the_payloads():
    from asset_engine import service
    for name in ("IDENTITY", "config_path", "read_config_db",
                 "search_payload", "doctor_payload", "identity_warnings"):
        assert hasattr(service, name), f"service.{name} missing"