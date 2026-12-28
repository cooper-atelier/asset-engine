# 0007 — Search ranking: per-term groups, column weights, hints as a contract

**Introduced:** rounds 10–13 (quality round), refined rounds 21–22.

**Problem.** Free-text search over assets+tags+facets+body with CJK, synonyms, and media presets needs one ranking story that scales — and agents misjudge "0 rows" as "the corpus lacks this subject" and go fetch externally.

**Choice.** Per-term AND-combined groups (each term's MATCH in its own subquery); bm25 with column weights (tags 8 > path 5 > facets 2 > body 1) instead of per-candidate rescans; the hero prior (×2 on photo/plate/vector, curated heroes ordered first) applies under `--media`/`--hero`; `--exact` demotes prefix-only rows (×0.5 + `why:substring`); `--diverse` folds near-dupes opt-in. Hints are a first-class response field: identity line, filter diagnosis, zero-row taxonomy (filter-killed / AND-killed / genuinely absent), synonym-bridge explanation.

**Cost.** Ranking complexity (the golden set in `test_ranking.py` is the regression net); `--diverse` can fold genuinely different crops of one work (the benchmark assessment's finding — hence opt-in).

**Alternative.** One flat MATCH over a joined view — rejected: FTS5 rejects MATCH inside an OR-branch of a join WHERE, and flat scoring lost the field-evidence tiers.