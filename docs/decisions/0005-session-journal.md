# 0005 — Session journal: engine-native events, not harness scraping

**Introduced:** rounds 19–20 (design + P0), hardened rounds 21–22.

**Problem.** The user wants a pi-shaped record: *while the user was doing X, which assets did the agent extract and what do they contain; when X finished, what was deposited — and why.* Two ingest designs: (A) the engine journals its own operations (deposit/extract/read events with purpose/tags/relation detail), (B) an adapter reads pi's session files after the fact.

**Choice.** A only. Hooks live where assets move: import/checkout/fetch (deposit/extract events), `asset_bundle` (read events), `relate` (note/relate). Purpose arrives via `--purpose`/`--note` or is asked later through `gaps` (the ask-user queue: sessions and events without a purpose, repairable via `annotate --event`). Explicit session refs are strict; a closed session needs `--allow-closed`.

**Cost.** Purpose depends on the agent actually passing it (mitigated: gaps + the SKILL recipe); B's richer context (full conversation) is not captured.

**Alternative.** B (scrape pi sessions) — rejected as idealized: a machine may run several harnesses, sessions are numerous and hard to correlate, and the engine already knows exactly which assets moved when.