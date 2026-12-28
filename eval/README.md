# eval/ — the public golden ranking set

One file: **`golden.py`** — the golden ranking set, split out of
`tests/test_ranking.py`'s history where it read as private production-
DB data. It is public by construction: a self-contained fixture corpus
(tagged photos/plates, untagged book figures, docs, hash-named SVG
caches) that `build_golden()` materializes and resolves expectations
from **anywhere** — CI included. `tests/test_ranking.py` imports it
(12 golden queries + the hero pins + the curation signal + the curated
filter + CJK rank/no-leak + coverage shape); the benchmark harnesses
can rank against it too.

The corpus-driven harnesses live in the **benchmark repo**:
<https://github.com/cooper-atelier/asset-engine-benchmark>

| what | where |
|---|---|
| L1 retrieval metrics over corpora + qrels (nDCG/Recall/MRR, zero-row, `--miss-file`) | `tools/eval_ae.py` (CLI-driven, any engine) + `tools/run_eval.py` (in-process) |
| deterministic synthetic corpus generator | `tools/gen_corpus.py` |
| L2 five-mode CJK latency bench + the committed 6k public subset | `bench/` |
| L3 task metrics (slot hit, sheet→checkout, rights completeness) | `tools/eval_tasks.py` + `tools/apply_l3.py` |
| L4 contract/invariants | the engine's own fixture suite (this repo) |

Both `run_eval.py` and the bench import asset_engine in-process and
resolve the checkout as `$AE_ENGINE` > the sibling `../asset-engine`;
their CI slices skip without one.

## Corpora + licensing

Full detail in the benchmark repo's `DATA_LICENSES.md`. Short version:
`gen_corpus` sets are yours (smoke/dev); miracl-zh-mini is
Apache-2.0 and beir-scifact/nfcorpus are CC-BY-SA-4.0 (public sets);
cmteb-t2retrieval is unlabeled upstream → local latency profile only;
`--corpus DIR` takes your own tree. qrels discipline: **eval-only,
never tuned on**; half the queries stay holdout.