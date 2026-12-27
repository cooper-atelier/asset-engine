# Changelog

## Unreleased

- **R22 round** (post-R21 retest review): `session gaps` filters bind
  the whole purpose-less predicate (a NULL-purpose session bypassed
  `--project`/`--since` — the exact population gaps exists for); an
  explicit `--session` onto a CLOSED session errors ("the seal
  boundary") unless `--allow-closed` on import/checkout/fetch (note/
  annotate stay allowed — user intent); `--diverse`'s tag+stem fold
  went opt-in `--diverse-stem` (a real corpus cannot tell same-work
  crops from a figure series without user intent), folded rows carry
  `+N also` in the sheet cell, and the fold window covers the offset
  (stable pages); `tag add/bulk --ns` strips an already-prefixed name
  (idempotent) and `added` counts the real attachment delta;
  subdrop covers every probe-hit branch (`--expand`/`--substring`
  keep `why:substring` + the demotion), the demoted class orders by
  prefix-token length difference, and prefix-only terms (no whole-word
  hits under the active filters) get the "top rows are prefix matches"
  hint; the zero-row filter diagnosis REPLACES the "fetch externally"
  coverage advice instead of ranking ahead of it; session/tag errors
  follow the exit-2 convention (`ValueError`, not `SystemExit`'s 1);
  `--db`/`AE_DB` paths that do not exist error instead of letting
  sqlite silently create an empty 0-asset db (verification find — the
  0-rows-incident family; only `ae init` creates).
- **R21 trust/contract round** (agent-feedback review): session refs
  STRICT (a bogus ref errors instead of silently closing the active
  session), duplicate-project open guarded (`--allow-multiple`),
  `gaps` returns the event DETAIL with per-line repair commands
  (`annotate --event <id> --purpose`), purpose inheritance
  (`purpose_inherited`) + backfill on annotate, `--session` on
  import/checkout/fetch, `show` hides reads unless `--all`; the
  config-db soft warning rides the structured output (`warnings` on
  every `--json`, search hints, doctor `db_candidates`, ≥10×
  checkout-DB comparison); zero-row FILTER DIAGNOSIS (a narrowing
  filter that emptied the result is named as such + meta/rights
  coverage + exact sub-hints); search rows carry rights
  (license/publishable/attribution_required) + era/medium;
  `report rights` / `report synonyms`; `--diverse` folds on provenance/
  relations/tag-overlap+stem too (`also: [ids]`, over-fetch, threshold
  flag); `--exact` demotion by default (`why:substring`); hero preset
  ranks curated above uncurated (`why:uncurated`); `--expand` fires on
  probe-hit terms + plural stems; `sheet` carries the full filter
  surface; `facets` era/medium/license/root/status/lifecycle/namespace
  + `--meta-keys`; `tag bulk --from-file`; checkout rights warnings +
  `--require-rights`; `works report --with-assets` (+ purpose in the
  part note); `tags --limit`.
- **Session journal** — schema v4 (`sessions` + `asset_events`): the
  engine journals what moved and why, pi-harness style. `ae import`/
  `fetch` record `deposit` events (tag snapshot at event time),
  `checkout` an `extract`, `get`/`preview` a `read` (active-session
  only); `ae session open|note|close|annotate|list|show|assets|touched|
  find|gaps` plus the MCP `session` action-tool. `--purpose` on
  import/fetch/checkout stamps the why at write time; `gaps` queues the
  ask-user purpose completion; a mid-session `relate` is stamped
  `relations.source='session'` and journaled. Design:
  `docs/design/session-journal.md`.

- Commit manual tag edits and full-text index updates together in CLI and MCP.
- Defer missing checks for incomplete walks and limited scans. Report affected
  roots in `incomplete_roots` and warn on stderr, including with `--json`.
  A failed stat protects only that path from missing checks.
- Handle Windows separators in references, manifests, render and translation
  inference, orphan reports and optimization. Add Windows CI coverage.
- Fit contact-sheet labels to cell width and support Windows CJK fonts and
  `AE_SHEET_FONT`. Pillow 10.1 or newer is required for sized default fonts.

## v0.1.0 — first release

A local, headless data-asset engine for agents: sha256 identity, any
registered roots, resumable scan, native format extraction, CJK-aware
FTS5 search with a description-layer bigram index, rights/provenance/
lifecycle, proposal-based optimize, contact sheets, checkout with a
credits trail, deposit import, near-duplicates, OKF description mirror,
one CLI + one MCP server (15 tools) + a bundled agent skill.

- **Identity & ingest** — sha256 (hardlinked mirrors collapse to one
  asset with N locations); root walk with a resumable `scan_state`
  cache, `.aeignore`, zero-byte + dangling-symlink guards.
- **Extraction** — format registry (`formats.py`, one line per ext) +
  `formats.d/` drop-ins; Pillow dims, box-walk durations (MP4/M4A/MP3/
  WAV/FLAC/OGG/Opus), SMF text events, SVG dims, ipynb cells, code/text
  bodies → FTS5 with identifier splits.
- **Search** — weighted bm25 (path/tags/facets/body) + bigram description
  index (schema v3); per-term CJK `(MATCH OR LIKE)` groups (mid-sentence
  recall); `--expand` cross-language bridging (tag aliases + editable
  synonym table); `--media`/`--hero` presets with the curated-hero ×2
  prior; `--curated` filter; LIKE-only tier ranked by batched idf × field
  evidence; zero-media hints for every shape.
- **Discovery & use** — `facets`, `sheet` (contact sheets, `#id + license`
  per cell), `preview`, `similar` (seed-bucket dHash), `get`/`path`,
  `checkout --credits` (copy out + rights trail + work part).
- **Deposit** — `works`, `import` (dedupe, placement, dry-run plan,
  `--keep-tree`, `--dropped`, reviewable report), `annotate --text-file`
  (SLM backfill), `adopt-manifest`/`adopt-okf`, `export-okf`.
- **Hygiene** — `infer-relations`, `optimize report/apply` (quarantine
  moves, never deletes), `report duplicates --near` (dHash), `report
  uncurated` (curation coverage), sidecars (export/import), `db
  check-fts`/`reindex-fts`/`gc`.
- **Surfaces** — `ae` CLI (~40 commands), MCP stdio server (15 tools,
  unknown-argument rejection, CLI↔MCP parity guarded by tests), agent
  skill + references.
- **Tests** — 159: self-contained golden ranking set, write→read-back
  matrix, format-registry guards, invariant sequences, mixed-ops
  gauntlet, parity, fuzz, AST dead-name guard. Committed real audio
  fixtures (vorbis-in-Ogg, FLAC, Opus).

License: [MITNC-1.1](LICENSE) (MIT + No Capture; source-available, not
OSI — see README §License).