# 0010 — Benchmark strategy: four layers, honest corpora

**Introduced:** round 23 (after the corpus assessment).

**Problem.** "Fast" and "good recall" had never been measured against a public corpus — only the author's own DB — and the first external assessment measured latency on a corpus too small to reproduce the cliff (6.7M chars vs 145M).

**Choice.** Four layers. **L1** retrieval regression on public corpora — `miracl-zh-mini` (Apache-2.0) + `beir-scifact` (CC-BY-SA, noted); C-MTEB runs locally only (unlabeled license). **L2** latency on scale — T2Retrieval (118k docs / 103M chars), segmented timing (membership vs scoring). **L3** asset surface — self-built (200–500 photo/plate/svg + slot annotations + rights), since public text corpora have 0 images/0 tags/0 rights. **L4** contract/invariants — the existing fixture suite + the golden ranking set (public by construction). qrels are eval-only (never tuned on); half the queries stay holdout; the harness maps all locations and unquotes docids.

**Cost.** L3 needs human annotation; license constraints split public vs local corpora.

**Alternative.** One corpus for everything — rejected: the assessment proved text corpora can't see the media surface at all, and a small corpus can't see the latency cliff.

**Status:** all four layers shipped, and the harnesses moved to their own repo — **[asset-engine-benchmark](https://github.com/cooper-atelier/asset-engine-benchmark)** (rebuild-from-source scripts + metric harnesses + recorded scores; no engine data). **L1** `tools/eval_ae.py` (CLI-driven, any engine) + `tools/run_eval.py` (in-process) + `tools/gen_corpus.py` + corpus v2's seven datasets (dev/holdout split, `expect_miss` strict negative controls — `run_eval --miss-file`: 20/20 zero-row on zh-mini/nfcorpus/scifact; the two harnesses agree on nDCG to 4dp). **L2** `bench/` (the five-mode latency benchmark + the committed 6k MIRACL subset + the T2Retrieval profile: engine p95 481 ms < 500 at 103.6M chars; `--ground-truth` checks hit counts against L2's `queries_hot.tsv`). **L3** corpus v2's media layer (627 assets / 115 slot needs / near-dup GT / rights — `tools/apply_l3.py` + `eval_tasks.py`: slot_hit@10 0.9913, precision 0.6522, rights coverage 100%). **L4** the fixture suite + the public golden set — which stays in the engine (`eval/golden.py`), the one benchmark-shaped file it keeps.