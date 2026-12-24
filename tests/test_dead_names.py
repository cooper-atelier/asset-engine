"""AST dead-name guard (REVIEW C.1: anti-reaccumulation).

Every module-level name defined in ``asset_engine/*.py`` must have at least
one reference outside its own definition site, counted across the repo:

- ``ast.Name`` nodes (any context) — minus the definition's own target,
- ``ast.Attribute`` accesses (``mod.func(...)`` — attr is not a Name node),
- ``from x import name`` bindings (ImportFrom aliases),
- string literals equal to the name (string-keyed dispatch: TOOL_FUNCS-style
  maps, ``register_extractor`` keys, extractor fields),
- a word-boundary match in ``pyproject.toml`` (console-script targets like
  ``asset_engine.cli:main``).

A name with zero references is dead weight and fails the guard. The allowlist
holds names referenced by convention outside the AST (import side effects,
documented public surface) — keep it short and justified. Runs in CI through
the normal pytest step.
"""

from __future__ import annotations

import ast
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
ENGINE = ROOT / "asset_engine"
TESTS = ROOT / "tests"

# name -> why it is allowed to have no code reference
ALLOWLIST = {
    "DROPINS_LOADED": "import side effect: load_dropins() runs at import",
}

DUNDER = re.compile(r"^__.+__$")


def _defs_in(tree: ast.Module) -> list[tuple[str, int, bool]]:
    """(name, lineno, is_assign_target) of module-level defs/assignments.
    Class/function bodies are not module level; methods stay out. Assign
    targets ARE Name nodes (counted in name_counts); def/class names are
    plain strings (not counted) — hence the flag."""
    out: list[tuple[str, int, bool]] = []
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not DUNDER.match(stmt.name):
                out.append((stmt.name, stmt.lineno, False))
        elif isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                if isinstance(t, ast.Name) and not DUNDER.match(t.id):
                    out.append((t.id, stmt.lineno, True))
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            if not DUNDER.match(stmt.target.id):
                out.append((stmt.target.id, stmt.lineno, True))
    return out


def test_no_dead_module_names():
    py_files = sorted(ENGINE.glob("*.py")) + sorted(TESTS.glob("*.py"))
    trees = {p: ast.parse(p.read_text(encoding="utf-8")) for p in py_files}

    # reference counters
    name_counts: dict[str, int] = {}
    attr_counts: dict[str, int] = {}
    string_counts: set[str] = set()
    import_aliases: set[str] = set()
    for path, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                name_counts[node.id] = name_counts.get(node.id, 0) + 1
            elif isinstance(node, ast.Attribute):
                attr_counts[node.attr] = attr_counts.get(node.attr, 0) + 1
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                string_counts.add(node.value)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    import_aliases.add(alias.asname or alias.name)

    pyproject_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

    dead: list[str] = []
    for path in sorted(ENGINE.glob("*.py")):
        defs = _defs_in(trees[path])
        for name, lineno, is_assign in defs:
            refs = name_counts.get(name, 0)          # includes assign targets
            refs += attr_counts.get(name, 0)
            if name in import_aliases:
                refs += 1
            if name in string_counts:
                refs += 1
            if re.search(rf"\b{re.escape(name)}\b", pyproject_text):
                refs += 1
            # subtract this name's own assign-target Name nodes in this file
            if is_assign:
                refs -= sum(1 for n, _, a in defs if n == name and a)
            # Local same-name variables inside functions count as refs —
            # conservative (may mask, never false-fail).
            if refs <= 0 and name not in ALLOWLIST:
                dead.append(f"{path.relative_to(ROOT)}:{lineno} {name}")
    assert not dead, "dead module-level names (add references or allowlist):\n" + "\n".join(dead)