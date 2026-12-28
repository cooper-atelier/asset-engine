# 0009 — Sidecars: export mirror, read-back import

**Introduced:** round 1 (export); round 10 (import + export round-trip).

**Problem.** TagSpaces-style sidecars make metadata portable, but two writers (the engine's DB and an agent editing JSON by hand) need a defined precedence or the tree and DB drift apart.

**Choice.** The DB is the source of truth. `export-sidecars` writes `.ae/<relpath>.json` per location (allowlist: tags by namespace, rating, lifecycle, relations, work, rights, note); `import-sidecars` reads them back (descriptions only write empty slots unless `--overwrite`; echo detection via folded-escape round-trip so a full-export overwrite doesn't mass-truncate long bodies; `tags_added` counts real deltas, not re-writes).

**Cost.** Round-trip fidelity depends on the echo rule staying in sync with the export escaper (tested both directions).

**Alternative.** Two-way sync with conflict resolution — rejected: no consumer needed it; agents either query the DB or deposit new assets, and hand-edited sidecars flow in through import.