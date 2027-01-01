"""tests/test_doc_links.py — the docs hygiene gate.

Three checks over the TRACKED files (git ls-files):

1. no dangling ``docs/`` file references — every ``docs/<path>`` mention with
   a file extension must exist on disk;
2. no dangling relative markdown links — ``[t](path)`` must resolve from the
   file's directory;
3. no residual round markers (``R12-3``, ``R21 P0-1``, ``P0-4``, bare
   ``R13``…) — the private QA ledgers (``docs/reviews/``,
   ``docs/decisions/``) may keep them; ``docs/`` is local by convention
   (untracked), so the shipped tree carries none. ``R0`` is exempt: it is
   the recommendation rung's name (decision 0011), not a round — rounds
   start at 1.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

DOC_REF = re.compile(r'(?<!")docs/[A-Za-z0-9_./-]+\.(?:md|py|toml|json|jpg|txt)\b')
MD_LINK = re.compile(r"\[[^\]]*\]\(([^)\s#][^)\s]*)\)")
MARKER = re.compile(
    r"\bR[1-9]\d{0,1}-(?:P\d+|[PNDR]\d+|\d+)\b"  # R12-3, R21-P0, R22-N4
    r"|\bR[1-9]\d{0,1} P\d+-\d+\b"               # R21 P0-2
    r"|\bP\d+-\d+\b"                             # P0-4
    r"|\bR[1-9]\d{0,1}\b"                        # bare R13 (R0 = rung)
)


def _tracked() -> list[Path]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True,
                         text=True, check=True).stdout
    return [ROOT / line for line in out.splitlines() if line]


@pytest.mark.parametrize("rel", [
    p.relative_to(ROOT).as_posix() for p in _tracked()
    if p.suffix in (".md", ".py", ".toml")
])
def test_no_dangling_docs_refs(rel):
    """A tracked file citing `docs/...` must cite a path the SHIPPED tree
    carries: missing on disk, or present only in the local (ignored)
    docs/ — the CI clone has no docs/, and a fresh checkout would dangle
    (the round-26 CI catch: recommend.py's docstring cited the local
    design doc)."""
    text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
    tracked = {p.relative_to(ROOT).as_posix() for p in _tracked()}
    bad = []
    for m in sorted(set(DOC_REF.findall(text))):
        p = ROOT / m
        if not p.exists():
            bad.append(m)
        elif m not in tracked:
            bad.append(f"{m} (untracked — shipped tree dangles)")
    assert not bad, f"{rel}: dangling docs refs {bad}"


@pytest.mark.parametrize("rel", [
    p.relative_to(ROOT).as_posix() for p in _tracked() if p.suffix == ".md"
])
def test_no_dangling_md_links(rel):
    text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
    base = (ROOT / rel).parent
    bad = []
    for target in MD_LINK.findall(text):
        if target.startswith(("http://", "https://", "mailto:", "<")):
            continue
        last = target.split("#")[0].rstrip("/").rsplit("/", 1)[-1]
        if "." not in last:
            continue  # extension-less: GitHub web-relative (advisories) etc.
        if not (base / target.split("#")[0]).exists():
            bad.append(target)
    assert not bad, f"{rel}: dangling links {bad}"


# the guard's exemptions: the guard's own docstring IS the definition,
# and the CHANGELOG is a ledger — it legitimately cites the rounds it
# ships (the same spirit as the untracked QA ledgers)
_LEDGER_EXEMPT = {"test_doc_links.py", "CHANGELOG.md"}


@pytest.mark.parametrize("rel", [
    p.relative_to(ROOT).as_posix() for p in _tracked()
    if p.suffix in (".md", ".py", ".toml")
    and p.name not in _LEDGER_EXEMPT
])
def test_no_residual_round_markers(rel):
    text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
    found = sorted({m.group(0) for m in MARKER.finditer(text)})
    assert not found, f"{rel}: residual markers {found}"