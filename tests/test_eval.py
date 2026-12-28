"""tests/test_eval.py — the golden set ships public.

The golden ranking set lives in `eval/golden.py` (split out of this
file's history: it used to read as private production-DB data). It is
public by construction — a self-contained fixture corpus that builds
anywhere — and the corpus-driven harnesses around it (run_eval,
gen_corpus, the five-mode latency bench, the L1-L4 metric suite) live
in the benchmark repo: https://github.com/cooper-atelier/asset-engine-benchmark
"""

from __future__ import annotations


def test_eval_golden_set_is_public():
    """The golden set ships under eval/ (the split) — the test file
    imports it, the harness could rank against it."""
    from eval import golden
    assert len(golden.GOLDEN) == 12
    assert len(golden.EXPECTED) == len(golden.GOLDEN)
    assert hasattr(golden, "build_golden")