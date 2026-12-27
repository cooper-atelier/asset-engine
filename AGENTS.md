# AGENTS.md — asset-engine contributor guide

Headless data-asset management engine: one core Python library + the `ae`
CLI + a hand-rolled MCP stdio server. This file is the **contributor** doc
(schema, scan semantics, invariants, module map). The **operator** contract
(commands, refs, query surface, works/sidecars, optimize workflow, MCP
registration, pitfalls) lives in the skill:

```text
skill/asset-engine/SKILL.md            # rules + recipes
skill/asset-engine/references/         # commands / contract / pitfalls
```

Install for cross-directory agent use (any cwd sees the skill):

```sh
ln -s <repo>/skill/asset-engine ~/.agents/skills/asset-engine
```

## Layout

```text
asset_engine/        # the library (db, scan, extract, formats, classify+rules,
                     # adopt, relations, search, importer, session, optimize,
                     # sidecars, exporting, near, sheet, okf, cli, mcp)
asset_engine/formats.d/  # L2 drop-in formats (or $AE_FORMATS_D)
tests/               # fixture corpus + review-round regression suites +
                     # feature tests + write/read-back matrix + invariant
                     # sequence + fuzz
skill/               # operator contract (see above)
data/assets.db       # the engine DB (gitignored)
```

## Database

- SQLite (WAL, foreign keys on) at `data/assets.db` by default; `--db`
  (before or after the subcommand) or `AE_DB` overrides. Roots live in the
  DB (`ae root add`) — no root env var. Every command opens and migrates;
  `ae init` just creates.
- **The DB is the source of truth.** Sidecars (`.ae/*.json`) are exported
  mirrors; `ae import-sidecars` folds externally edited mirrors back
  (tags/rating/rights only — the one sanctioned read-back).
- Schema **v3** tables: `assets` (sha256 UNIQUE identity) · `locations` (N
  paths per asset — hardlinks merge; **one live location per path**: an
  in-place content change supersedes the stale location and the old asset
  goes `status='missing'` when it loses its last location) · `scan_state`
  (resumable scan cache, committed every 500 files) ·
  `tags`/`asset_tags`/`tag_aliases`/`tag_parents` · `works`/`work_parts` ·
  `relations` · `rights` · `provenance` · `texts` (**incl. `body` — the text
  source of truth**) · `assets_desc_fts` (**v3**: contentless FTS5 over the
  description layer — adopted descriptions (`meta.manifest_desc`/`meta.okf`)
  + tags + path, CJK runs pre-split into bigrams by `search.bigram_tokens`;
  mid-run CJK matches score via bm25 instead of the LIKE scan; kept in sync
  by `refresh_fts`/`reindex_fts`) · `assets_fts` (**contentless** FTS5, index only,
  `rowid = asset_id`; column reads return NULL — consumers use `rowid`) ·
  `collections`/`collection_assets` · `optimize_runs`/`optimize_proposals`
  (case-keyed staging).
- FTS is maintained manually (no triggers): `scan` refreshes every file;
  every tag/metadata write site calls `search.upsert_fts_row`/`refresh_fts`
  on the touched assets. Code-file bodies are indexed with camelCase/
  snake_case identifier splits (`getTimeline` → `get timeline`). Search
  semantics + tokenizer: contract.md §Query surface; rebuild via
  `ae db reindex-fts` (from `texts.body`). Drift is auditable with
  `db.check_fts()` (CLI `ae db check-fts`, MCP `db` action `check_fts`):
  per-tag `asset_tags` vs FTS `tags_text` counts + row delta. Every
  refresh call site must COMMIT after refreshing — adopt/okf once
  refreshed-then-closed and the index silently drifted (R15-1).
- `db.gc_assets()` (shared by CLI `db gc` and the MCP `db` tool): collects
  `status='missing' ∧ lifecycle='superseded'` assets older than `--days`.
  Invariants: a live (non-gone) location blocks collection; the `<=`
  cutoff is `now_iso()`-format UTC (same-second eligible); a
  `version-supersede` verdict (`ok ∧ superseded`) is never collected.
  Selection detail + output shape + FK cascade list: contract.md §`db gc`.

## Scan contract (read-only)

- `ae scan` never moves/renames user files. The only file-mutating operations
  in the engine are `optimize apply --quarantine-dir`, `ae import`
  (place-then-ingest; `--link move` is the only variant that leaves the
  source), and quarantine's move.
- Walk: `os.walk(followlinks=False)`; skip dirs `.git node_modules
  __pycache__ .venv venv .ts .TagStudio .ae thumbs` + `<root>/.aeignore`
  (gitignore-style, **file rules apply too**) + `.DS_Store`/`.aeignore`/
  `.gitignore`; zero-byte files skipped; dangling symlinks counted
  `unreadable`.
- `scan_state` (path → inode/size/mtime_ns/sha256) makes rescans resumable:
  unchanged files skip hashing; committed every 500 files, so interrupted
  scans resume mid-root.
- Extraction runs on new/changed files only; `scan --reextract` re-runs
  extractors on unchanged files (backfill for assets scanned before an
  extractor existed, or after fixing a drop-in — a clean re-run also clears
  a stale `meta.extract.error`).
- Identity: sha256. Hardlinks across roots collapse to one asset with N
  locations. `is_primary`: a location under a `library/` path segment (the
  curated copy) wins, else first inserted — no root-name hardcoding.
- Deleted files: missing-pass marks locations `note='gone'`, assets with no
  live location `status='missing'`. Failed file stats count as `unreadable`
  and protect just that path. Failed walks or exhausted limits defer missing
  checks for the affected roots (`incomplete_roots` in CLI/MCP results,
  stderr warning even in CLI JSON mode).
- In-place content change: the path's location moves to the asset owning the
  new bytes (stale location deleted — one live location per path); the old
  asset goes `status='missing'` if it loses its last location, with
  `lifecycle='superseded'` (unless generated/quarantined) so "edited in
  place" stays distinguishable from "file lost" — and `ae db gc` can collect
  it. Counted in `summary.superseded`.
- Root self-heal: the scan_state fast path relinks `root_id` when a root was
  removed and re-added, so `--root` filters / sidecars / the missing pass
  recover on the next scan.
- **Invariant (R3-1/R4-1):** a live (non-gone) location ⇒ `status='ok'`.
  The lifecycle rollback is **conditional on the old status**: `missing ∧
  superseded` (auto-demoted by an in-place edit) re-qualifies to `active`;
  `ok ∧ superseded` (a `version-supersede` verdict, status untouched)
  **survives any rescan** including `--rehash`. Maintained in both the hit
  fast path and the slow path — delete-then-restore, version rollback and
  import relocate all re-qualify the asset (`last_seen` bumped).

## Optimize rules (engine semantics)

| rule | detects | proposes |
|---|---|---|
| `render-generated` | render-path asset with a generated-by target | tag `role:render` + lifecycle `generated` + quarantine |
| `render-orphan` | render-path asset, no generator found | same + review note |
| `version-supersede` | non-latest of a version chain (text-ish roles only) | lifecycle `superseded` + tag `value:superseded-candidate` |
| `ocr-noise` | ocr-candidate, unsymbolized, unrated | tag `value:ocr-noise-candidate` + quarantine |
| `generator-keep` | py that is a generated-by target | tag `role:generator` + lifecycle `active` |
| `unlocated-source` | works with no source part | report-only checklist |

Quarantine proposals execute only with `--quarantine-dir` (every location
moves; `note='quarantined'`; never deletes). Relation vocabulary lives in
`relations.RELATION_TYPES` (`--force`/`force:true` escapes).

## Module map

| module | role |
|---|---|
| `db.py` | connect/migrate (v4), tag helpers (`ensure_tag`/`add_tag`/`remove_tag`/`tags_of`/alias+parent tree; explicit `ns` + an already-prefixed name strips the prefix — idempotent, R22 N4), `set_rating`, `gc_assets`, `check_fts`, `primary_path` |
| `model.py` | `norm_tag` (NFC)/`split_tag`/`tag_display` + `SOURCE_RANK` |
| `scan.py` | walk + scan_state + sha256 + hardlink merge + supersede + missing pass + `.aeignore` |
| `formats.py` | the format registry (REVIEW appendix B): one `Format` per ext; every ext-set in the engine derives from it; `EXTRACTORS` + `MIME_OVERRIDES` + `load_dropins` (`formats.d/` / `$AE_FORMATS_D`, broken modules isolated) |
| `extract.py` | table-driven off `formats.FORMATS`: Pillow dims, mp4 boxes, MP3 frames, WAV RIFF, FLAC STREAMINFO, OGG pages, SMF (duration + text events), SVG dims, ipynb cells, text bodies → `texts.body`, `write_body` (SLM backfill) |
| `classify.py` + `rules.py` | facet NULL-fill; starter TOPIC_RULES/subtype/tag rules kit; ext-sets + `KIND_BY_EXT` derived from the registry |
| `adopt.py` | manifest + list-scan adoption; works/collections CRUD (`works_add`) |
| `relations.py` | generated-by / translation-of / version-of / part-of / ocr-hint + `RELATION_TYPES` |
| `search.py` | search + `resolve_ref` + `reindex_fts`/`refresh_fts`/`reindex_desc` + `asset_bundle` + stats + `bigram_tokens`/`bigram_phrase`. Query: per-term AND groups — Latin probe→MATCH/miss→LIKE; **CJK (or `--substring`): `(desc-bigram OR MATCH OR LIKE)`** (R12-1/R13; FTS5 rejects MATCH inside an OR-branch of a join WHERE, so each MATCH lives in its own subquery); score = correlated `bm25(assets_fts,5,8,2,1)` + `bm25(assets_desc_fts,8)`, NULL only when neither index matched; the LIKE-only tier ranks by `_rank_score` (idf × field evidence: tag 8 > path 5 > body 1 — R13 §2.3); `--media`/`--hero` presets multiply hero kinds (photo/plate/vector) by 2 (R17-1) **and order curated heroes above uncurated** (R21 P2-1, the rest marked `why:uncurated`); `--expand`/`--kind` lists + category aliases — synonyms fire even on probe-hit terms (group form, R21 P2-2) + a plural stem (`students`→`student`→its vocabulary); `--exact` stays the hard filter while the default demotes prefix-only rows (×0.5 + `why:substring`, R21 P1-9); `--diverse` folds on dHash / shared provenance / relation edges (tag-Jaccard+stem only with `--diverse-stem`, R22 N2), `also:[ids]`, over-fetch ×3 (R21 P1-8); rows carry rights (license/publishable/attribution_required) + era/medium (R21 P1-2); `media_hint` covers zero-row (R16-1), fetch-vs-buried (R17-4), and zero-row **filter diagnosis** — a narrowing filter (`_NARROW_KEYS`) that emptied the result is named as such, with meta-coverage + rights-coverage + exact sub-hints (R21 P1-1); namespace-coverage hint for empty tag namespaces (R21 P1-6); stale-index shapes (R15-2). R18: per-row `why` (tag:/synonym:/path/body/desc/like) + `curated`; `--min/max-width/height` + `--orient` + multi-license + `--era`/`--medium` (meta JSON via json_extract); `hints[0]` = db identity line; zero-row extra hints (top tags/categories/--expand). R22: the filter diagnosis REPLACES media_hint's zero-row coverage advice (`suppress_coverage`, N6); prefix-only terms (prefix hits, no whole-word hits under the active filters) get the "top rows are prefix matches" hint + the demoted class orders by prefix-token length difference (N5); `--diverse-stem` opts the tag+stem fold back in (N2), the fold window covers the offset and slices after folding (stable pages) |
| `importer.py` | `ae import` (dedupe, place, ingest, metadata, report; `--dry-run`/`--keep-tree`/`--dropped`) + `checkout_paths` (the reverse: copy out + credits + work part; `--work` writes a `used_for <date> -> <dir>` note (+ the R21 `--purpose`), rights gaps named in `warnings` + `⚠ no license recorded` in CREDITS, `--require-rights` refuses before any move, R21 P1-3) + `tag_bulk_file` (the R21 P1-6 batch entry, shared CLI/MCP; `added` counts the real attachment delta — a re-run adds 0, R22 N4). Journal hooks: every imported/relocated item records a `deposit` event, every checkout an `extract` event (P0); `--session` pins the target (R21 P0-2; `allow_closed` appends to a closed session, R22 N3) |
| `session.py` | the session journal (P0/P2, design in `docs/design/session-journal.md`): `sessions` + `asset_events` (v4), uid (32-symbol base32, time-sortable), resolution explicit > `AE_SESSION` > newest-open — **an explicit ref is strict** (a bogus one errors, R21 P0-1), implicit open on deposit/extract/note (project = cwd), duplicate-project open guarded unless `allow_multiple` (R21 P0-2), `record_event` (never commits — hook-safe; purpose inheritance marked `purpose_inherited`, R21 P0-3), tag snapshots at event time, `list/show(reads hidden unless include_reads)/assets/touched/find/gaps(+event detail, filters bind the whole purpose-less predicate — N1)/annotate_event`, `journal_stats` for doctor/db info. R22 N3: an explicit ref onto a CLOSED session is a post-hoc append across the seal — errors unless `allow_closed` (note/annotate are user intent, always allowed). Hooks: the read one lives in `search.asset_bundle` (active-session only); a mid-session `relate` is stamped `relations.source='session'` (SOURCE_RANK) and journaled note/relate (P2) |
| `exporting.py` | `ae export` — CSV/JSONL/BibTeX read-only snapshots |
| `near.py` | dHash near-duplicates (report-only, meta-cached; identical hashes fold into `exact_groups`, bounded heap keeps the closest `limit`, `total_pairs` counted pre-truncation; `--threshold ≤ 7` pigeonhole bound, R10-1; `--all`; `params` echo) |
| `fetch.py` | `ae fetch` — the optional external adapter (R18 §2.8): Commons `generator=search`+imageinfo → thumb at a standard width (1280/960/500/330) → sha256-URL cache + real UA + 429/5xx backoff (stdlib urllib only) → import with per-file rights (extmetadata or forced) + provenance. Not a crawler; `search_fn`/`fetch_fn` injectable for tests |
| `optimize.py` | report/apply + quarantine |
| `sidecars.py` | `.ae/` export + `import_sidecars` read-back |
| `sheet.py` | `ae sheet` — Pillow contact sheets (D4); placeholder cells for non-raster sources; third label line (dims + why + `+N also` for folded rows, R22 N2) for search rows; `search --sheet` reuses `items_from_rows`/`make_sheet` |
| `okf.py` | `ae export-okf`/`adopt-okf` — OKF description-layer mirror (frontmatter hand-parsed incl. `|`/`>` block scalars; recursive adopt; `--overwrite` + `skipped_nonempty`; `meta.okf={"sha","desc_written"}`; DB stays truth) |
| `cli.py` / `mcp.py` | surfaces (parity guarded by `test_cli_mcp_parity`). DB resolution (R13-1, R18 P0): `--db` > `AE_DB` > config (`$XDG_CONFIG_HOME`/`~/.config` + `asset-engine/config`, absolute paths R19-4, validated: missing/foreign/temp-with-0-assets fall back to walk-up with a warning R18 P0-2) > walk-up repo root; only `init` creates — and a `--db`/`AE_DB` path that does not exist errors instead of letting sqlite silently create an empty db (R22 verification find). The config-db soft warning rides the **structured output** — `warnings` on every `--json` (via `_out`; `stats` included), search `hints[1:]`, a checkout-DB comparison when ≥10× larger (R21 P0-4). `bin/ae` keeps the caller's cwd (`--project`), hints on writes, and applies its default only when the config is absent OR invalid (R19-1/R19-2/R18 P0-6). Every `--json` payload carries `db_path`+`assets`; search `hints[0]` is the db identity line (R18 P0-4); `ae doctor` reports the environment (P0-5) + `db_candidates` (each source's path + asset count, R21 P0-4). `sheet` carries the full search filter surface (`_search_kwargs`, R21 P1-4); `report rights|synonyms`, `facets --field era/medium/license/root/status/lifecycle/namespace --meta-keys`, `tag bulk --from-file`, `works report --with-assets`, `tags --limit` (R21) |

## Tests

```sh
uv run pytest tests/ -q        # 245 tests, seconds
```

Fixture corpus (`tests/conftest.py`): a generic book tree (source ebook,
chapter md + translation, fig PNGs, manim render mp4, scripts, hardlink
pair, version pair) + committed real audio fixtures (`tests/fixtures/`:
2 s stereo vorbis-in-Ogg + FLAC + Opus). Suites: per-module basics,
review-round regressions keyed to IDs (P0-1…P2-20, N1–N11, R3-1…R3-4,
R4-1…R4-3, R5-1…R5-5, R6-1…R6-7 + R7-1, R8-1…R8-2, R14-1…R14-6,
R15-1…R15-3, R16-1…R17-3, R18-1…R18-6, D-1…D-5, R21 P0-1…P2-4,
R22 N1–N7), a SELF-CONTAINED
golden ranking set (`test_ranking.py`, R18-3: builds its own fixture
corpus — 12 golden queries + hero pins + the R18-1 curation signal +
the curated filter + CJK rank/no-leak + coverage shape; runs anywhere),
format registry tests (A-1…A-8 coverage +
B.4 guards + drop-in loader + extractor-error
lifecycle), a write→read-back matrix (every mutating command read back
through search/get/export), a seeded 150-step invariant sequence, a
mixed-ops gauntlet (optimize verdict / import / quarantine / root churn),
CLI↔MCP parity, query/ref fuzz, feature tests, the session-journal suite
(`test_session.py`, P0/P2: hooks through the real funnels, resolution
order, verbs, gaps queue, find, mid-session relates, CLI/MCP flows), and
the AST dead-name guard (`test_dead_names.py`, REVIEW C.1).

## MCP server (`ae mcp`)

Newline-delimited JSON-RPC 2.0 over stdio, no SDK; 18 tools. Wire semantics
(error codes, unknown-argument rejection, tool list, client registration):
contract.md §MCP server. CLI↔MCP parity is guarded by
`tests/test_regressions.py::test_cli_mcp_parity`; the dead-name guard in
`tests/test_dead_names.py` keeps both surfaces honest (C.1).

## Rejected designs (considered, not built)

- **An algorithm/vector library** (Faiss, numpy, hnswlib): 13.7k images ×
  64-bit dHash is 110 KB and bucketed multi-index hashing already gives
  the pigeonhole guarantee; a 384-d float16 vector column would be ~10 MB
  — SQLite blob + exact scan if it ever matters. No C++/BLAS dep.
- **In-engine embeddings / semantic search**: stays **L0-external** — a
  VLM/LLM pass writes captions via `annotate --text-file` (or OKF
  adopt); the engine stores text, not vectors. (`ae sheet` + `--near`
  cover "find similar" visually.)
- **HNSW/graph indexes, IVF/PQ quantization**: overkill below ~100k
  vectors; revisit only if vectors enter the engine at that scale.
- **`--near --threshold > 7`**: the 8×8-bit scheme's recall bound is 7;
  above it, reject instead of silently under-reporting (R10-1). An
  `nflip`-style widening would need a different bucketing, not a bigger
  threshold.
- **Multi-user service / watcher daemon**: one DB, one operator, cron
  rescans (`scan_state` makes them cheap).
- **OKF as storage**: mirror shape only — the DB is the source of truth;
  write-back goes through explicit, idempotent `adopt-okf`.
- **Query-time tag-parent inheritance**: `tag_parents` stay declarative
  hints (documented), not search semantics.
- **FTS over the session journal** (the pi analogy's tempting shape):
  journals are hundreds of rows a year — LIKE over purposes is instant;
  `session find` is the whole surface.
- **Retro harness-log ingestion** (design §5 option B): one machine may
  run several pi agents and other harnesses; identifying *the* session
  that touched the engine means guessing across all of them. The agent
  that did the work opens the journal; missing purpose is the gaps
  flow's job, not log archaeology.
- **Hero exclusion vs demotion** (R21 P2-1): `--hero` keeps uncurated
  rows reachable (offset past the curated ones) instead of dropping
  them — the tier orders, the `why:uncurated` mark explains.
- **`--exact` as the default ranking mechanism** (R21 P1-9): the
  default demotes prefix-only rows (×0.5 + `why:substring`) so a
  whole-word hit wins but the page still fills; `--exact` stays the
  hard filter for the rare case that needs it.
- **Tag+stem as a default `--diverse` signal** (R22 N2): on a real
  corpus it cannot tell same-work crops (the Aquinas quadrant photos:
  identical tags, dHash 30+ apart, distinct source_paths) from a
  chapter's figure series (figure-2-1..2-10: the SAME shape) — no
  threshold separates them, so the fold went opt-in (`--diverse-stem`);
  the opt-in IS the discriminator.
- Discipline notes borrowed from Faiss's AGENTS.md: new index/search
  behavior gets a test first; a test suite longer than the change is a
  smell, not a badge.

## Design provenance

Contracts extracted during development from: Hydrus (sha256 identity,
namespaced tags, headless API split), TagStudio (folder-library
sync/reconcile, tag inheritance), Omeka-S (EAV store), TagSpaces (`.ts/`
sidecars), OpenDam (⚠ day-ahead market MILP — case-keyed staging pattern
only), czkawka (dHash algorithm), Papis (text export adapters).