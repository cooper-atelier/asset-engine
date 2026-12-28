# 0001 — Scope: an asset library for agents, and a body index worth the name

**Introduced:** round 23 (positioning decision); the capability it covers grew over rounds 10–13.

**Problem.** The engine is simultaneously (a) an asset/media library for agents — sheet, preview, checkout+credits, rights, session journal, hero ranking — and (b) a full-text engine over a 145M-character document body. The README led with "(b), CJK + full-text bm25", but unicode61 tokenizes a CJK run as one token, so Chinese body queries fell through to LIKE and cost 15–21 s at production scale. One review treated (b) as the product, eight rounds of agent feedback treated (a) as the product.

**Choice.** Do both, with (a) as the product: the body bigram FTS index (migration v5) makes MATCH the primary path and demotes LIKE to drift diagnostics; the README claims CJK+bm25 only once `bench/` numbers exist, and until then states the LIKE fallback honestly. A slow-query hint names the LIKE tier when a CJK/substring term scans the body.

**Status:** shipped — v5 indexes every body; on the 145M-char production db 数学 21.2 s → 0.28 s, 几何 15.1 s → 0.30 s, 椭圆 4.76 s → 0.31 s (index +8%). The README claims are measured, not aspirational.

**Cost.** The bigram index roughly doubles index size (validated on a copy before shipping); two retrieval paths to keep honest (`db check-fts` audits both).

**Alternative.** Narrow to (a) and drop the full-text claim — rejected because the corpus *is* documents, and agents legitimately ask content questions; narrowing would have meant shipping a known 20 s query with a shrug.