# 0003 — CJK retrieval: probe → LIKE fallback → bigram body index

**Introduced:** rounds 12–13 (recall fix + description-layer bigram index); revised round 23 after the benchmark assessment.

**Problem.** FTS5's unicode61 tokenizer treats a CJK run as a single token, so a query term inside a sentence never probes — and the first fix (LIKE over the body) scaled with *hit count*, not result count: 15–21 s for 数学/几何 on the production DB.

**Choice (three layers, in order).**
1. Query side: per-term AND groups; CJK/`--substring` terms use `(desc-bigram OR MATCH OR LIKE)` — FTS5 rejects MATCH inside an OR-branch of a join WHERE, so each MATCH lives in its own subquery.
2. Index side: a description-layer bigram index (v3) over manifest/okf captions, then the **body** bigram index (v5) making MATCH primary and LIKE a drift diagnostic. **Shipped** — v5's query expression OR-joins the term's bigrams (the reference model in the corpus's `eval_retrieval.py`: any bigram matches, bm25 ranks by how many), so a natural-language question hits the docs holding its content words; `--any` OR-combines multi-term queries (AND-kill diagnosis when every term has hits alone).
3. Scoring: bm25 column weights instead of per-candidate LIKE rescans — the benchmark assessment proved the latency cliff was the per-candidate correlated bm25 subquery (batched: 数学 20.2 s → 0.68 s), not the LIKE scan.

**Cost.** Bigram indices ≈ 2–4× body size in index bytes; two FTS tables to keep drift-audited.

**Alternatives.** `tokenize='trigram'` — rejected: breaks terms under 3 characters (单字/双字 queries are common). External segmenter (jieba) — rejected: a dependency in a stdlib-FTS design.