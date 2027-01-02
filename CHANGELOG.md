# Changelog

## Unreleased

- **The round-28 review round** (the sim→LoRA critical review —
  composite 7.5/10: engineering 9.0 / method 6.5 / result credibility
  6.0): the temporal holdout's "NDCG +15% — cleared" did not survive
  its own re-computation (42/100 holdout purposes verbatim in train;
  paired LoRA−R0 NDCG@5 +0.041, CI [−0.011, +0.094]; sim SNR ≈0.21;
  desc_cos dead on 90% of candidates — global top-300 vs a lexical
  slate; n=20 trained 2 optimizer steps on the reference kernels).
  The fixes: **subject-level holdout** (`--holdout-subjects` — the
  regenerated 2000-moment sim: 403 holdout moments, zero purposes
  shared with train), desc_cos over the served slate (155/155
  non-zero), per-(subject, asset) latent, `--vec-k` wired; eval_recovery
  ships moment-bootstrap CIs on every metric + per_moment always +
  none/skip/abstain AUCs separately + `--eval-holdout`; learning_curve
  on the FROZEN holdout with the PAIRED bootstrap vs R0 + `--accum`;
  run_v1's `--manifest` holdout filter; the training path's real
  blocker found — flash-linear-attention's ops need triton, which has
  no macOS wheel (the wrapper's warning named the wrong package) —
  with `--max-tokens 4096` measured 1.9× cheaper per token; the
  engine's criterion scrubs machine paths (**RENDER_VER 2** — 68/200
  sim events carried `/Users/...` inside a description, and the render
  is training input). The calibration statistic is batched @ full
  slate (7.46 vs real 7.4). **The curve landed** (n=20/50/100/200 on
  the 3k sim's frozen holdout — 403 moments, paired bootstrap vs R0):
  NDCG@5 0.389 → 0.388 → 0.393 → **0.407** (R0 0.417); the paired CI
  closes monotonically, [−0.051, −0.006] → **[−0.032, +0.012]** —
  n=200 is the first point whose CI contains zero. ECE is learned by
  n=20 (0.031 → 0.005, 6×) and flat after; the abstain gate rises with
  n (skip-AUC 0.476 → 0.567, none-AUC peaks 0.659). Vs the zero-shot
  readout: a clear win on every metric; vs the R0 control: converging
  but not crossed at n=200 — the crossover sits just past the curve's
  resolution (SNR 0.2, 403 moments). 530 tests.
- **The sim→LoRA round** (v1's execution, review §3; decision 0013): the
  P0 contract + the data generator + the pipeline. **P0** — the synthetic-session
  contract: `session open/annotate --synthetic` (`sessions.meta.
  synthetic`), the moment rule / probe / export excluding simulated
  sessions (never the gate, the dev/holdout split, or the promotion
  count), doctor counting both marks; `journal_moments`/`export_for_train`
  gain `include_synthetic` (the SIM's own read of its own journal — the
  real gate always excludes), and the startlux export envelope carries
  the target under BOTH `targets` (the trainer's key) and `target`
  (the audit copy). **P1** — the simulator (benchmark
  `tools/simulate_users.py`): N virtual users with task-side purposes
  (never asset-derived), the engine's real recall + R0 render, a utility
  model with R0-BLIND components (desc bge-m3 cosine + per-(user, asset)
  latent), batch acceptance (NegBin 7.4/24) + position bonus + none/skip;
  ground truth rides a manifest, the journal rides the sim db.
  Calibration against the real stats: batch mean 7.2 (real 7.4), none
  11.5%, max 20. **P2** — `run_v1.py` (export → temporal split → the
  kernel's own trainer — the bench copy with the MPS device line, the
  same-kernel render + letter-softmax CE the server serves with — →
  merged dir); `eval_recovery.py` (recovery top-1/NDCG@5/pairwise vs
  the known utility ranking, calibration ECE/Brier vs the soft target,
  none-ROC); `learning_curve.py` (the n-sweep with moment-bootstrap
  CIs). The R0 control arm on the sim: top-1 7.5% / NDCG@5 0.30 /
  pairwise 52.6% — the headroom the adapter must beat. **The first trained
  adapter (n=100, 2 epochs, dev_loss 4.61 → 3.23) clears the stop
  condition**: on the honest holdout slice (moments ≥ 100, never trained on)
  it beats R0/v0 on NDCG@5 — 0.312 vs 0.271/0.274 — with 4× better
  calibration (ECE 0.007 vs 0.027) and +0.18 none-AUC (0.694 vs 0.515);
  top-1/pairwise inside R0's noise band. **The transfer test**: the adapter
  backtested `--paired` on the real 14 moments — 1W/1L/0T, report-only (13/14
  moments offer no taken asset in the top-25 — the coverage problem showing
  through; the reading is "no catastrophic sim→real regression"). The engine
  suite grows the synthetic-contract test with the export side; 529 total.
- **The round-27 review round** (v0.2.0 critical review): 7 findings
  (2 P1 / 3 P2 / 1 P3) + the sim→LoRA feasibility plan. **R27-1** the
  vec index became reproducible — `vec_text` embeds the ROOT-RELATIVE
  path (portable; the absolute prefix was one machine's), schema **v7**
  stamps every row with `text_ver`/`embedder_rev`/`max_len`, and a build
  finding a different generation under one label REFUSES without
  `--rebuild` (doctor + `vec info` report staleness and the embedded-text
  composition — "semantics or filenames" answerable). **R27-2** query
  encoding symmetry — queries carry the bge-m3 retrieval instruction
  (`AE_VEC_QUERY_PREFIX` opts in; docs embed bare — and the A/B on the
  journal's 14 real purposes measured BARE queries at ~1.5x the
  instructed recall on catalog-style docs, 16.4% vs 10.9% at k=10: the
  instruction is tuned for passage retrieval, so the default is empty),
  `vec info` reports the text composition. **R27-3** `--vec` respects `--limit` (SEATS the
  returned window — `--vec 25 --limit 5` returns 5, not 25) and joins the
  FIRST page only (offset pages repeated members). **R27-4** `stats`
  rides the response on both surfaces (`vec`: model/k/added/embed_ms/ms/
  media_added; `ms` now covers the embedder load — the one-shot wall
  clock agrees). **R27-5** prompt identity — recommend events + the
  `--for-train` manifest carry `kernel_ver` (sha256 over the kernel
  package) and `prompt_template_hash` (the render version + sha of the
  canonical prompt, compiled from jevfmt's SOURCE), the shared
  train/serve prerequisite for v1 and the simulator. **R27-6** coverage
  convention — the probe's numbers are the TEST-EXCLUDED moments, moment
  count noted; `coverage_slate: null` now says WHY (0/N moments have a
  frozen candidate list); the backtest probe carries `gate: true`.
  **R27-7** the page's vec members count toward the media/hero hints;
  worker stderr rides a drain ring ("embedder died" carries the
  diagnosis); weights are LOCAL-ONLY (no HF-id fallback, worker
  hub-offline — a missing install is a clear error, not a 2.3 GB
  download). **P0 of the sim→LoRA plan** (the review's §3.6): the
  synthetic-session contract — `session open/annotate --synthetic`
  (`sessions.meta.synthetic`), the moment rule / probe / export
  excluding simulated sessions (never the gate, the dev/holdout split,
  or the promotion count), doctor counting both marks. Coverage after
  the reproducible rebuild (14 moments,
  test-excluded, bare queries): **5.4% → 16.4% (vec10) → 21.8%
  (vec25)** — the root-relative text itself lifted coverage ~2 points
  over the absolute-path index. 10 new tests (`test_vec.py` + the
  kernel-identity + synthetic-contract tests); 529 total.
- **The v2 embedder** (decision 0012): bge-m3 1024-dim embedding recall.
  Schema v6 `asset_vecs` (fp16 per model, PK (asset_id, model) — two
  embedders coexist for the A/B); `vec.py` — the embedder subprocess in
  the model venv (JSONL lines, `AE_VEC_WORKER` the test seam), the
  incremental build (commits per batch, resumes), brute-force cosine over
  a cached fp32 matrix (no ANN at 38k), and `recall_rows` — the
  membership half of the quota union: k seats, deduped, filter-applied,
  joined POST-FOLD (the diverse fold's 3× over-fetch window sliced a
  union's tail members away — found on the real-DB smoke, 0 vec members
  surviving). Surfaces: `ae vec build|info|search`, `--vec K
  [--vec-model M]` on search/sheet/recommend (the recommend event's
  filters record which calls used vector recall — the training
  provenance), MCP tool #20 `vec` (info/search; build is CLI-only) +
  `filters.vec_k` on search + top-level `vec` on recommend. `path_mix`
  gains a `vec` tier (attribution above `like`); `QUOTA["vec"] =
  MAX_CANDIDATES` (vec_k IS the cap; R0b never re-sinks a semantic
  member). Degradation: empty table / dead embedder → the lexical window
  + `stats["vec"]` + a hint. numpy joins the deps. The worker's response
  read rides a daemon thread + queue — `select.select` is sockets-only on
  Windows (WinError 10038 on a pipe handle, the first CI run's Windows
  failure). **Measurements (real DB, 38,423 vectors, 78.7 MB, 28–35 min
  build):** coverage 5.4% →
  17.2% (vec10) → 22.6% (vec25), zero-moments 10→7 — the ≥50% v1 gate
  still binds, so recall stays the live experiment; `vec search 玫瑰窗
  哥特教堂` tops with the actual rose-window photo (cos 0.70); recommend
  path_mix fts 8 / vec 10, the vec members surviving R0 into the slate.
  31 tests (`test_vec.py`).
- **The round-26 review round** (books synthesis + the R25
  verification): 10 new findings (2 P1 / 5 P2 / 2 P3) + 8 books
  tightenings + 8 framework suggestions, applied. **R26-1** the probe's
  circularity — the main probe is the journal's REAL purposes
  (`coverage_real`, the gate); synthetic queries ride `--synthetic-file`
  as a tuning set (`probe.synthetic`, `gate: false`). **R26-2** dual
  coverage — `coverage_slate` from the frozen `detail.candidates`
  (the reranker's ceiling) beside `coverage_recall` (the gate).
  **R26-3** test sessions — `session open/annotate --test`
  (`sessions.meta.test`); the probe, the export and the backtest
  exclude them; the prod verification session marked; doctor counts
  them. **R26-4** `dropped_by_cap {count, event_ids}` + `--cap` (the
  `-0` slice trap fixed). **R26-5** browse-event hygiene — one
  `_visible_filters` rule, sheet `out` basename, preview root-relative
  segment, scan root NAMES. **R26-6** the scan event rides a CHANGE
  (`missing` is state — only its INCREASE counts). **R26-7**
  `readout_ver`/`letter_ids_hash`/`model_temp` on every event (A2's
  prerequisite). **R26-8** coin/interleave mutual exclusion —
  `--interleave`/`$AE_REC_INTERLEAVE` team-draft, `experiment` field.
  **R26-9** `abstain_raw` (uncalibrated, not a verdict). **R26-10** the
  sanitize marker lock. Plus: R0b per-path quotas with first-path-wins
  attribution + `path_mix` (B-7, Q6 "now"), the superseded hard
  exclusion + `--include-superseded` (B-6), `journal_moments` — the
  ONE moment rule (Q3: recommend events first, stated purposes only,
  inherited creates no moment), `ae journal purge` (retention), doctor
  `journal_hygiene`, `backtest.json` schema_ver 2 + the benchmark
  repo's `results/recommend/README.md`, the books B-1…B-8 tightenings,
  the architecture doc §12. 484 tests (+11 net — the
  ledger exemption drops one param case).

- **The round-25 review round**: the external re-test of the ladder
  (8.0/10 — 15 issues + 10 framework suggestions) applied in full. Two
  P0s: `--exclude tag:X` was an *inclusion* filter (the exclusion
  entry point demanded the asset HAVE the tag → `tag_not`; production
  nocturne rows 12→0) and `--k>25` crashed / collided `Z` with none
  (clamp + assert). The query-shape flags (`--any`/`--expand`) never
  reached recall (a long CJK task query: 0 rows → 25 with `--any`),
  and R0 ignored the LIKE tier (the control vector went all-zeros on
  LIKE-only queries — the tier test keys `why` now). Plus: the ε-coin
  control arm (seeded, `arm`/`coin` in the event — real-db seed 61
  flips to R0-serves + shadow scoring); the OPTIONS-space score
  contract (`scores_index` — scores and scores_r0 were two different
  index spaces); chance-corrected confidence fields (`p_max`/
  `n_options`/`chance_corrected`); export hygiene (accepted-only
  default + `--include-unresolved` + per-session cap + status
  semantics); the count-cache state fingerprint (a session close was
  invisible to it — the MCP long-process class); the browse layer
  (`ae sheet`/`preview`/`scan` journal note events — the coverage
  probe's root cause becomes observable); `coverage_probe` as a doctor
  staple + the benchmark repo's `tools/backtest_recommend.py` (probe +
  paired R0-vs-v0 over the journal's moments: 4.5% coverage, 13/15
  none-vs-taken); the `_parse_model_answer` recorded-fixture seam (CI
  maps a recorded answer with no weights); the cross-project
  attach warning; `--query` alias + the MCP recommend `filters` object;
  `_sanitize` on every corpus-derived field entering the render.
  473 tests (+22).
- **Eager profile validation**: a broken `--profile`/`AE_PROFILE` now
  fails **every** command with exit 2 (search/facets/sheet never loaded
  the rules lazily and silently ran the built-ins); `doctor` is exempt
  and reports the state — `profile: {path, source, valid, error}`, with
  the vocabulary section degraded instead of tracebacking. 461 tests.
- **The benchmark split**: `bench/` (the five-mode CJK latency
  benchmark + the committed 6k public subset + 20 terms) and the
  in-process eval harness (`run_eval.py`, `gen_corpus.py`) + their
  test slices moved to
  [asset-engine-benchmark](https://github.com/cooper-atelier/asset-engine-benchmark)
  — the engine keeps `eval/golden.py` (the public golden set; L4
  reuses this suite). Engine modes of the bench resolve the checkout
  as `--engine` > `$AE_ENGINE` > `../asset-engine`; their CI slices
  skip without one. 473 → 459 tests (the doc-hygiene gate is
  tracked-file-parameterized; the move removed five tracked files).
- **The recommendation ladder** (decision 0011): `recommend.py` — the
  engine-first SLM ladder behind `ae recommend` / MCP tool #19: engine
  recall → R0 (RRF fusion over the engine's own tiers + shrinkage-gated
  reuse) → house render (25 candidates + none, seeded shuffle for
  position-bias control) → letter readout (one forward pass over the
  option letters; subprocess or `AE_REC_SERVER`)
  → recommend event when a session is open (stored render, batch-aware
  resolution — a moment averages 7.4 acceptances — R0 control vector).
  The coverage probe (real db: 4.5% ≪ 50%) re-scoped the next experiment
  to recall (the embedder); v0 ships as control arm + data collection.
  `ae model` (discovery, letter pin, route, counters),
  `ae session export --for-train` (soft targets over the accepted
  letters), search events day-0. 447 tests (+22).
- **The post-body-index review round**: `--any` over bare probe terms
  (a bare MATCH in an OR-branch of a join WHERE crashed it — the shape
  it exists for: long queries carry a term the index lacks; subquery
  membership + one OR-joined bm25 pass, and branch B's membership list
  stopped dropping probe terms from mixed CJK+Latin AND queries); the
  desc index stopped bigramming the BODY (a desc-layer asset's own text
  was scored twice, ~2× — 纪天's top row went -19.16 {bigram -12.49,
  desc -6.67} → -13.79 {bigram only}); `score_parts` carries
  `substring_demote` (score = Σparts × prior × substring_demote);
  `tag_display` is prefix-idempotent (the session snapshot rendered
  `subject:subject:zz`); a >256-char term says so in a hint; the
  slow-query budget labels a hint for ANY slow query, not just the LIKE
  tier ("does not abort"); a `--kind` value naming a category is a
  category alias only when no asset carries it as a kind (the corpus
  finding: `category='photo'` shadowed the 537 photos); the test suite
  got session-level `XDG_CONFIG_HOME` isolation (two init tests had
  persisted pytest temp paths into the real config — the round-6
  wrong-DB class). Corpus v2 wiring: `bench --ground-truth` (L2 hit
  counts), `eval/run_eval.py --miss-file` (L1 strict negative control
  — 20/20 zero-row on zh-mini/nfcorpus/scifact), the L3 task layer
  (slot_hit@10 0.9913, precision 0.6522, rights 100%).
- **Body-index round** (schema v5): `assets_body_fts` — every text body
  pre-split into overlapping bigrams; a CJK term's query is its bigrams
  OR-joined (the reference retrieval model), the body LIKE demoted to
  drift diagnostics. On the 145M-char production db: 数学 21.2 s →
  0.29 s, 几何 15.1 s → 0.31 s, 椭圆 4.76 s → 0.31 s (all six review
  queries 0.29–0.33 s wall after the desc rebuild; the `ms` field
  200–234 ms); index +22 MB (+4%, 513 → 535 MB incl. the rebuild).
  Batched bm25 (one MATCH pass per index into a temp table instead of a
  correlated subquery per candidate row —
  the cliff scaled with hit count, not `--limit`); `--any` (OR-combined
  terms + the AND-kill zero-row diagnosis); the slow-query guard
  (`--max-ms`, default 1000 — a LIKE-tier body scan says so in a hint);
  `ms` + `score` (2dp) + `score_parts` (bm25_body/bm25_bigram/
  bm25_desc/prior) on every search row; `db check-fts` audits the desc
  and body indexes (rows/expected/missing); the LIKE-tier evidence
  ranking now applies in both query assemblies; session uid tail 3 → 5
  chars (the 3-char tail collided ~1% of runs).
- **Surface & eval round**: `service.py` — the payload builders both
  surfaces share (identity/config/doctor/search payloads + the
  vocabulary count); `mcp.py` imports no cli private (AST layering
  test). MCP `search` keeps 14 top-level params and moves the rarer
  filter surface into a `filters` object (unknown keys error);
  `ae --help` groups commands (Browse/Edit/Move/Admin) and the search
  flags into groups. **profile.toml** (`--profile`/`AE_PROFILE`):
  `[topics]`/`[dirs]`/`[hero]` extend the built-in rule sets;
  `ae doctor`/`ae report synonyms` report the 0-hit vocabulary.
  `eval/` — the golden ranking set split out of tests into the public
  `eval/golden.py`, `run_eval.py` (nDCG@10/Recall/MRR/top5-usable/
  zero-row misjudge/p50-p95, all-locations docid mapping, `--baseline`
  diff) + `gen_corpus.py` (deterministic smoke set). `bench/` — the
  five-mode latency benchmark with the committed 6k MIRACL subset
  (Apache-2.0) + the T2Retrieval profile: engine p95 481 ms < 500 at
  103.6M chars (like-tier 863, grep 11,736, trigram 20/20 zero rows on
  2-char terms). Query terms cap at 256 chars (SQLite's LIKE pattern
  complexity limit — a pasted paragraph used to take the query path
  down); the zero-row AND-kill diagnosis; the desc-index table guard
  (a dropped index can't take the query path with it).
- **Guard round**: `session gaps` filters bind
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
- **Trust/contract round**: session refs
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
  `relations.source='session'` and journaled.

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