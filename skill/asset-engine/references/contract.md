# Contract

## Scan coverage and sheet labels

CLI and MCP scan summaries include `incomplete_roots` when a directory walk
fails or the scan budget is exhausted. The CLI warns on stderr even with
`--json`. A failed file stat increments `unreadable` and defers only that
path, so unrelated deletions are still detected. Incomplete
roots retain previous missing-file state for paths that were not verified.
Check storage availability and rerun an unlimited scan before cleanup.
The `missing` count covers only roots checked for missing files.

On Windows, asset references and manifest paths accept either separator.
Sheet labels try installed Windows CJK fonts and otherwise use Pillow's
default. Set `AE_SHEET_FONT` to a readable TrueType/OpenType font path to
override the selection on any platform.

## Ref resolution

Every command taking an asset ref (`get`, `path`, `tag`, `rate`, `relate`,
`annotate`, `works part add`, `collections asset …`) accepts, in order:

1. integer → `asset_id`
2. 64-hex → `sha256`
3. absolute path (matched against `locations.path`)
4. root-relative path (`book/fig/fig01.png`, `imports/…`)
5. a registered manifest id (stored as `assets.meta.manifest_id`)

Path lookups order by `is_primary DESC` — the primary location always wins.
`ae path <ref>` prints just the primary location path.

## Query surface (`ae search`)

- Facet filters: `category/kind/subtype/topic/project/status/lifecycle`
  (equality), `root` (has a location under), `license`
  (comma-joined multi-value), `rating_min`/`min_bytes`/`max_bytes`
  (range), `min_width`/`max_width`/`min_height`/`max_height` + `orient`
  portrait|landscape|square (The dims columns, pure SQL),
  `has_dims`, `publishable`, `era`/`medium` Meta JSON via
  `json_extract`, free-form — `annotate --meta '{"era": …}'` writes).
- Tags: repeated `--tag` = AND; `--tag-not` = NOT EXISTS; `--tag-ns NS`
  constrains bare tags to NS. Namespaced tags (`style:gothic`) match on
  namespace+norm; a bare tag matches any namespace. `tag_aliases` resolve.
  `--subject X` is the `--tag subject:X` convenience.
- Response anatomy: `hints[0]` is the db identity line
  (`using db <path> (N assets)` — "the environment is the first
  filter"), then any config-db warnings; every `--json`
  payload on both surfaces carries `db_path` + `assets` (+ `warnings`
  when the config db is soft-suspect). Rows carry `why` (which field
  hit: `tag:<name>`, `synonym:<a>→<b>`, `path`, `body`, `desc`, `like`,
  `substring` (Prefix-only match), `uncurated`
  (under a media/hero preset)), `curated` (the signal), and the
  rights/meta fields: `license`/`publishable`/
  `attribution_required` (null = **no rights row** — not "checked") +
  `era`/`medium` (meta JSON). `--publishable` keeps only
  `rights.publishable=1` — an asset without a rights row counts as not
  publishable (`ae report rights` shows the coverage). `--exact`
  matches FTS tokens without the prefix wildcard and suppresses the
  LIKE tier for Latin (Francis ≠ francisco); the DEFAULT demotes
  prefix-only rows instead (score ×0.5 + `why:substring`) so a
  whole-word hit wins but the page still fills; the demoted class
  orders by prefix-token length difference, and when a term
  has prefix hits but NO whole-word hits under the active filters the
  hint says "the top rows are prefix matches". `--diverse` folds
  near-dups out in rank order on dHash ≤ `--diverse-threshold` (5, the
  `ae similar` metric), shared provenance `source_path`, or a
  `part-of`/`variant-of` relation edge — tag Jaccard ≥ 0.8 with an
  ≥8-char filename-stem prefix folds only with `--diverse-stem`.
  A real corpus cannot tell same-work crops from a chapter's
  figure series without user intent — the opt-in IS the
  discriminator); the kept row carries `also: [ids]` and the sheet
  cell says `+N also`; the page over-fetches ×3 (window covering the
  offset) and slices `[offset, offset+limit)` AFTER folding, so
  paginated pages stay stable. Under a media/hero
  preset, curated hero rows rank ABOVE uncurated ones.
  `--sheet PATH` (+ `--cols`/`--thumb`) renders the result page as a
  contact sheet with a dims+why third label line (CLI-only — MCP agents
  read rows). Zero-row queries get: **filter diagnosis** — when a
  narrowing filter (`era/medium/orient/min|max width|height/
  publishable/license/curated/rating_min`) emptied the result,
  "N rows without --X — the filter, not the corpus" + meta-coverage
  (`meta.era has 0 values…`) + rights-coverage + exact sub-hints;
  a tag filter naming an EMPTY namespace gets the namespace
  coverage hint; `--expand` reports its actual effect
  ("added N synonym/stem variants — still 0 rows"); plus
  top-tags/categories guidance (agent feedback ⑩).
- Free text (`--query`): one AND-combined group per term. len≥2 Latin:
  FTS5 probe (`"term"*` prefix); probe hits AND-combine into one `MATCH`,
  a miss becomes a LIKE condition. **CJK terms (or `--substring` on any
  term): `(FTS OR LIKE)`** — unicode61 tokenizes a CJK run whole, so the
  prefix probe only hits sentence-initial positions; the LIKE fallback
   (`%term%`, escaped, against `locations.path`; `texts.body` only when
   no bigram index covers the term) restores mid-sentence recall
   (Without it, CJK recall was 10–30%).
   `--expand` additionally ORs the term's `tag_aliases` targets +
   `rules.SYNONYMS` (bidirectional, editable CN/EN starter table) merged
   with `~/.config/asset-engine/synonyms.json` (same shape, extend-not-
   replace; `ae tag alias add` is the per-tag alternative), LIKE against
   path/body/**tags** (cross-language bridge).
   **Description-layer bigram index** (schema v3): CJK terms
   also probe `assets_desc_fts` — adopted descriptions (`meta.manifest_desc`
   /`meta.okf`) + tags + path with CJK runs pre-split into overlapping
   bigrams — so mid-run CJK matches score via bm25 instead of the LIKE
   scan. Kept in sync by `refresh_fts`/`reindex_fts`.
   **Body-layer bigram index** (schema v5): every `texts.body` is
   pre-split into overlapping bigrams (`assets_body_fts`); a CJK term's
   query expression is its bigrams OR-joined (the reference retrieval
   model: any bigram matches, bm25 ranks by how many — a natural-language
   question hits the docs holding its content words). The body LIKE scan
   is **demoted to drift diagnostics**: when the index covers the term
   (a CJK run ≥ 2), membership is `(body-bigram OR desc-bigram OR probe)`
   and the path/tag LIKEs stay (cheap, filename evidence); `--substring`
   keeps the LIKE tier (explicit substring semantics); single-char terms
   stay on LIKE. Populate: the v5 migration + `ae db reindex-fts`
   (~0.5 s per 145M chars for the tokenization; the FTS5 build is the
   slow part — ~78 s on the 33k-asset production db). Audit:
   `ae db check-fts` reports `desc_*`/`body_*` rows/expected/missing.
- `--any`: OR-combine the terms (a long natural-language query
  AND-combined returned 0 rows on 49.5% of the nfcorpus qrels — every
  term had to hit the same row). Works over bare probe terms too
  (subquery membership + one OR-joined bm25 pass) — a bare MATCH in an
  OR-branch of a join WHERE is "unable to use function MATCH in the
  requested context". A zero-row multi-term query where every term has
  hits alone gets the AND-kill diagnosis ("try --any or fewer terms")
  instead of the fetch-externally advice.
- Slow-query guard: `search` times itself; past `--max-ms` (default
  1000 — labels a hint, does NOT abort) a CJK/`--substring` probe miss
  that scanned the body via LIKE says so ("went through the substring
  fallback — LIKE over N body chars in X ms"), and any slower query
  reports its ms. The response carries `ms`.
- Ranking: score = `bm25(assets_fts, 5, 8, 2, 1)` + `bm25(assets_body_fts,
  2)` + `bm25(assets_desc_fts, 8)`, NULL only when no index matched. The
  bm25 components are **batched**: one MATCH pass per index into a temp
  table instead of a correlated subquery per candidate row (the cliff
  scaled with HIT COUNT, not --limit — 数学 20.2 s → 0.68 s on the
  production body before the v5 index). Rows carry `score` (2dp) +
  `score_parts` (`bm25_body`/`bm25_bigram`/`bm25_desc`/`prior`, plus
  `substring_demote` on demoted rows) — the invariant is
  `score = Σ bm25 parts × prior × substring_demote`. The desc layer
  indexes `manifest_desc` + tags + path; the BODY lives in the body
  index only (indexing it twice scored desc-layer assets ~2× on their
  own text). The
  LIKE-only tier ranks by a synthetic score — per-term idf × field
  evidence (tag name 8 > path 5 > body 1), the evidence batched into a
  temp table once per term — in **both** assemblies (branch A's LIKE
  tier used to sort by asset_id silently). `--media`/`--hero` multiply
  **curated** hero rows by 2 Photo/plate/vector AND a
  curation signal — a tag, a description, or a non-hash file name;
  hash-named bulk exports stop outranking real material. Paris photo
  #33 → #1). Rows carry `name` (basename) alongside `path`. Snippets
  from `texts.body`, final page only.
- `--media`: preset `kind IN (photo, plate, image, vector, animation,
  video, font, music)`; `--hero`: the same narrowed to photo/plate/
  vector. `--curated`: tag ∨ description ∨ rating — the
  "someone looked at this" set. `--kind` accepts repeated/comma values,
  and a value naming a **category** acts as `--category` — but only
  when NO asset carries it as a kind (a `category='photo'` used to
  shadow `kind='photo'` and filter the 537 photos down to the handful);
  `--exclude-kind` subtracts; commas split inside list elements too
  (`--kind photo,plate`). When a free-text query with no media
  filter returns rows whose PAGE shows no media kind, the hint counts the
  FULL hit set (one COUNT): `hint: N media hits in the full result set…`
  (or `0 media hits…` when the set truly has none; the page-based
  hint used to say 0 while media sat below). With `--tag` active and
  zero media, the hint instead names the two causes of that shape — a
  stale FTS index (`ae db check-fts`; ASCII terms have no LIKE fallback,
  so drift is invisible for them while CJK still matches via
  `texts.body`) or a term with no coverage (`ae tag alias add` /
  `synonyms.json`).
- Response shape (CLI `--json` **and** MCP `search`):
  `{"rows": [...], "hints": [...], "media_hits": N|null,
  "hero_hits": N|null, "stats": {...}}` — both counts are full-set (a
  media/hero preset computes them even at zero rows; `hero_hits` needs
  the preset and counts only CURATED hero rows), else `null`; vec
  members that JOIN the page count toward both hints. `stats` is the
  search out-param, made visible: `ms` (the WHOLE search — including
  the embedder's load, which the one-shot wall clock agrees with),
  the slow-query guard (`like_scan`/`body_chars`/`term_truncated`),
  and `vec` (`model`/`k`/`added`/`embed_ms`/`ms`/`media_added` or the
  `error` that degraded it to the lexical tier). The vec join is
  FIRST-PAGE-ONLY and seats the returned window (a full page gives up
  its weakest tail). Hints cover every zero-media shape: zero rows
  (--tag guidance / coverage / external fetch), `media_hits == 0`
  (corpus lacks the subject → fetch externally), `hero_hits == 0`
  (book figures dominate → `--hero`), hero buried (→ `--hero`),
  `--tag` active (stale index / missing coverage).
- Enum-ish filters validate up front: unknown `--root`/`--category`/… →
  `error: unknown …` (exit 2), not an empty list.
- Default excludes `status='missing'` (ghosts — no path to open); opt in
  with `--status missing`.

## Source priority (tags & relations)

`manual (3) > rule (2) > manifest (1) > scan (0)`. A stronger source is never
downgraded by a weaker one; `tag add` / `relate` (manual) always win; rule
re-runs are idempotent. Tag normalization: NFC, lowercase, spaces→
underscores. `tag_parents` are declarative hints (no query-time inheritance
yet). Aliases resolve on lookup in both directions: `tag add <alias>`
interns the **target** (no tag fork; `tag remove` already did), and
`--tag <alias>` / `--tag-not <alias>` match the target's assets.

## Optimize workflow

1. `ae optimize report` → run_id + proposals (state `proposed`). Rules:
   `render-generated`, `render-orphan`, `version-supersede`, `ocr-noise`,
   `generator-keep`, `unlocated-source` (report-only checklist of works
   without a source part).
2. Review: `sqlite3 <db> "SELECT rule, action, payload, COUNT(*) FROM
   optimize_proposals WHERE run_id=<id> AND state='proposed' GROUP BY rule,
   action, payload"` (or the `--json` per-rule summaries).
3. `ae optimize apply <run-id> [--rule …] [--action …] [--yes]` → proposals
   flip to `applied` (idempotent). Non-interactive without `--yes`: exit 2
   with a hint.
4. **Quarantine** (opt-in): `render-generated`/`render-orphan`/`ocr-noise`
   also emit `action='quarantine'` proposals. They execute only with
   `--quarantine-dir D`: **every** location moves to `D/<root>/<relpath>`,
   `note='quarantined'`, lifecycle `quarantined`. Never deletes. Without the
   flag they stay `proposed` (`deferred_quarantine`).

## `db gc`

Collects assets that went `missing` via in-place supersede
(`lifecycle='superseded'`, status untouched by verdicts) older than `--days`.
Details (single source; AGENTS.md carries only the invariants):

- Live-location guard: `NOT EXISTS` a non-gone location — flags alone are
  not trusted; a skewed flag cannot delete a live asset.
- Cutoff compares `last_seen` in `now_iso()` format (`%Y-%m-%dT%H:%M:%SZ`,
  UTC) with `<=` — same-second eligible; a strict `<` would drop assets
  superseded within the same second (`--days 0` = everything eligible).
- Negative `--days` errors (exit 2).
- Dry-run first; identical output shape both modes:
  `{collected, dry_run, days, rows (per-table pre-check counts),
  asset_ids (dry-run only)}`.
- A `version-supersede` verdict (`ok ∧ superseded`) is never collected.
- Delete cascades: FK covers locations/asset_tags/work_parts/relations/
  rights/provenance/texts/collection_assets/optimize_proposals;
  `scan_state` and the contentless FTS row are deleted explicitly.

## Sidecars

Export: per location under a root, `<out or <root>/.ae>/<relpath>.json`,
allowlisted (TagSpaces cleanMetaData analog):

```json
{"asset_id": 123, "sha256": "…", "path": "…",
 "tags": {"tag": ["…"], "style": ["…"], "role": ["…"], "value": ["…"]},
 "rating": 4.0, "lifecycle": "active", "status": "ok",
 "relations": [{"type": "generated-by", "target_path": "…", "direction": "out"}],
 "work": {"title": "…", "role": "figure"},
 "rights": {"license": "…", "credit": "…", "attribution_required": false, "publishable": true},
 "note": "…"}
```

`direction`: `out` (asset is src) / `in` (asset is dst). Zero-byte/missing/
gone locations skipped; re-export overwrites. Options: `--dry-run`,
`--only-tagged`, `--skip-kinds a,b`.

Read back (`ae import-sidecars`): tags → manual, rating, rights. Relations/
work/lifecycle stay engine-written.

## Works + roles

`works` kinds: book | topic | project | series | episode Episode
works for slot-based projects) (`dir` unique). `work_parts`
roles: `source` (ebook) · `original_md` · `translation` · `figure` ·
`render` · `draft` · `supplement` (book-dir conventions fill these at
`adopt-listscan`); project consumption uses free-text roles like `reference`.
`works report <id>` shows the per-role part coverage (the slots);
`checkout --work <id>` writes a `used_for <date> -> <dir>` note.
Relation types: `generated-by` · `version-of` (src newer → dst older) ·
`translation-of` (zh → original) · `part-of` (part → work representative) ·
`duplicate-of` (manual only) · `variant-of` · `source-of`.

## Session journal (`ae session …`)

The journal records **what moved, when, why** — pi journals the
conversation; the engine journals the asset events of the conversation,
plus a pointer back to it (`harness`/`harness_session_id` are optional
metadata the agent supplies; nothing reads a harness's log files).

Tables (schema v4, additive): `sessions` (uid, project, harness,
purpose, status open|closed, opened/closed) + `asset_events`
(session_id, asset_id, kind, op, detail JSON, purpose_note, source,
created_at). Event kinds: `deposit` (import_paths funnel — every
imported/relocated item; already_present is a dedupe hit, not an
acquisition) · `extract` (checkout_paths) · `read` (asset_bundle —
**only when a session is already active**, no implicit open) · `note`
(on demand — and the hooks: `op=search` from day 0, the **browse
layer** `op=sheet`/`op=preview`, `op=scan` session-level batch notes,
`op=relate`) · `recommend` (the ladder's call: the STORED render +
cand_order + scores/scores_r0 + arm/coin + the confidence context +
`readout_ver`/`letter_ids_hash`/`model_temp` (the probability space's
identity — calibration stratifies on the version) + `kernel_ver`/
`prompt_template_hash` (the render identity — the kernel hashes its
own source tree and the CANONICAL prompt it renders, because the
event stores the structured row and the KERNEL renders the prompt;
letter-token training is prompt-format sensitive, so the export
manifest carries both and the trainer re-renders with the same
kernel) + `path_mix` (seated rows per recall tier) + `experiment`
({coin, interleave} — the phasing record)).
Sources: `agent` (hooks) | `user` (note/annotate).
`detail` carries `{dest, src, tags}` at deposit time — the tag snapshot
uses `tag_display`, so "what did it contain when it entered" survives
later retagging.

Resolution: explicit ref (uid or id) > `AE_SESSION` env > newest open.
The deposit/extract/note paths **open one implicitly** (project = cwd)
when none is active; `record_event` never commits — the caller's
transaction covers it (the get hook commits its own read branch).

Queries: `list` (project/since/status filters, per-kind counts) ·
`show` (the timeline: events with asset name + tag snapshot; `read`
events hide unless `--all`; recommend events carry their `resolution`
— status / accepted ids / negatives count, the decision moment's
readable view) · `assets` (the assets a session
moved, deposited/extracted flags) · `touched <ref>` (reverse: every
session that touched one asset, with purposes) · `find <text>` (LIKE
over `sessions.purpose` + event `purpose_note` — the journal is
hundreds of rows a year; FTS here would be dead weight) · `gaps
[--project P] [--since ISO]` (the ask-user queue: sessions without
purpose + the deposit/extract events without purpose_note — WITH the
event detail (id/asset/kind/project), each line printing its repair
  command; absence is a visible state, not a silent hole.
  The filters bind the WHOLE purpose-less predicate — parens matter,
  a NULL-purpose session used to bypass `--project`/`--since` entirely
 ).
`--purpose` on import/checkout/fetch stamps the event why at write
time; an event WITHOUT its own purpose inherits the session's (marked
`purpose_inherited` — one forgotten flag no longer opens a permanent
gap); `annotate` fills session purposes after the fact AND backfills
the session's events; `annotate --event <id> --purpose "…"` fills a
single event (the gaps repair path).
Integrity: **an explicit session ref is STRICT** — `close 999`
with a bogus ref errors instead of falling through to the active
session (the old fallback sealed provenance on the wrong boundary,
exit 0 and reporting the wrong session as changed); a second `open`
for a project that already has one open errors naming the uid unless
`--allow-multiple` (parallel agents disambiguate via `AE_SESSION`);
`--session <uid|id>` on import/checkout/fetch pins the journal target
instead of racing the newest-open fallback. an explicit ref
onto a CLOSED session is a post-hoc append across the seal boundary —
it errors ("pass --allow-closed") unless `--allow-closed`; `note`/
`annotate` are user intent and stay allowed on closed sessions.

Browse layer: `ae sheet` (op=sheet, deduped like search events on
query+filters) and `ae preview` (op=preview, every look) journal what
the agent LOOKED at, not only what it took — the coverage probe's root
cause was that assets were chosen from contact sheets and the journal
could not see browsing. `ae scan` journals a session-level `note`
(op=scan: roots + counts) — **never** a deposit event, so resolution
stays extract-only and "when did this batch arrive" stays queryable.
HYGIENE (one rule for every event that carries them): user-visible
filters only (`_visible_filters` — empties and internal defaults like
diverse_threshold die), sheet `out` stores the BASENAME, preview stores
the root-relative SEGMENT (not the absolute path), scan stores root
NAMES, and a scan event rides a CHANGE — `new+updated` deltas plus the
`missing` INCREASE vs the last scan note (`missing` is state; a
persistent dangling count would disable the guard forever).
Test sessions: `session open/annotate --test` marks a verification
session (`sessions.meta.test`); the coverage probe, the export and the
backtest EXCLUDE it — a moment from verification scaffolding is not a
decision. `--no-test` unmarks; doctor counts them.
Simulated sessions: `--synthetic` marks the v1 training plan's VIRTUAL
USER (`sessions.meta.synthetic`) — the same exclusion set, because a
simulated moment is not a real one: it never enters the gate, the
dev/holdout split, or the promotion count (the simulator lives in its
own db; the mark is the belt when one leaks). Doctor counts both.
Retention: `ae journal purge --before ISO [--project P] [--dry-run]` —
events older than the stamp die (sessions stay; the uid mapping is
cheap); `--for-train` files are prompt copies and leave with the
operator's rm.

Training export: `ae session export --for-train [--include-unresolved]
[--include-synthetic] [--cap N] [--format jsonl|startlux]` (CLI) /
session tool `action=export` — the STORED renders (never re-rendered),
soft targets over the batch-accepted letters, negatives, the R0 control
vector. The startlux envelope carries the target under BOTH keys —
`targets` (the trainer's: `finetune_lora` reads `rec["targets"][qid]`)
and `target` (the audit copy) — plus the render identity
(`kernel_ver`/`prompt_template_hash`). `--include-synthetic` is the
SIM's own export (its db's virtual users ARE its training data); the
real library never passes it (synthetic moments never enter the pool,
the gate, or the dev/holdout split).
Hygiene: accepted-only by default (a superseded/miss/pending window
carries an all-zero target; `--include-unresolved` ships them for
eval/audit), the newest `EXPORT_SESSION_CAP` (20, `--cap`) per session
with the victims REPORTED (`dropped_by_cap {count, event_ids}` — a
silent truncation is unauditable), test sessions excluded,
`status_semantics` + `scores_index` in the payload. **The event
contract is frozen**: `scores` and `scores_r0` are both in OPTIONS space
(`scores_index: "options"` — one index space, the none slot included);
`arm`/`coin` record the ε-coin control draw (treatment | control |
cold); `p_max`/`n_options`/`chance_corrected` the confidence context.

Moments (ONE definition — `journal_moments`, shared by the doctor
probe, the export and the benchmark backtest): a session WITH recommend
events yields one moment PER recommend event (key `rec-<event_id>`,
taken = the window resolution, slate = the stored candidate list); an
extract-only session yields `(session, purpose)` groups over events
whose purpose was STATED — `purpose_inherited` creates no moment; test
sessions and cross-project attaches are excluded. The probe reports TWO
coverage numbers: `coverage_recall` (a fresh top-cap replay — the
improvable lower bound, THE GATE) and `coverage_slate` (the assets the
ladder actually rendered — the reranker's historical ceiling). Synthetic
queries (`--synthetic-file`) are a SECONDARY tuning set (`probe.synthetic`,
`gate: false`) — they never enter the gate (circularity: a query
generated from an asset's stored fields rewards the retriever for
matching its own generator).

P2 additions: a relate made **while a session is active** is stamped
`relations.source='session'` (rank above manual; `model.SOURCE_RANK`)
and journaled as a `note/relate` event carrying the session identity
the bare flag alone would lose; `find` as above. Privacy: purpose/note
text is free text agents and users write — it can quote the
conversation. The journal stays local: no export/sidecar surface ships
it (when `ae export` learns sessions, this becomes an export caveat).

MCP: one `session` tool, `action` param (open/note/close/annotate/
list/show/assets/touched/find/gaps/export) — the established action-tool
pattern.
`doctor` and `db info` carry `journal_stats` (sessions/open/events/
active uid) + the `coverage` probe (the recall-first gate, read-only
replay of the journal's moments: coverage / accepted@k / none-vs-taken).

## Near-duplicates (`report duplicates --near`)

Pillow dHash (8×8 gradient, 64-bit) cached in `assets.meta.dhash`.
shape: assets with an **identical** hash fold into `exact_groups`
(`{dhash, count, members[≤10], members_total}`) — never expanded into
C(n,2) pairs; near pairs are enumerated over unique-hash representatives
with cross-bucket dedupe, counted as they go (`total_pairs`, pre-
truncation), and the closest `limit` are kept in a bounded heap. Output:
`{images, hashed, cached, unreadable, threshold, exact_groups,
exact_group_assets, candidate_pairs, total_pairs, oversized_buckets,
pairs, truncated}`. Candidates, never decisions. Bounds and shape:
`--threshold ≤ 7` (the 8×8-bit bucketing is multi-index hashing; the
pigeonhole bound guarantees recall only for distance ≤ 7 — above it the
candidate set is silently incomplete, so `> 7` is rejected);
`--all` returns every within-threshold pair (no `--limit` truncation);
the report echoes `params: {dhash, blocks, threshold, bucket_cap}`
(index_factory-style reproducibility).

## Discovery + checkout + OKF (G.4)

- `ae facets [--field F] [--meta-keys]` — values + counts + a sample
  asset_id per value for category/kind/subtype/topic/project/tag +
  `era`/`medium` (meta JSON), `license` (rights), `root`,
  `status`, `lifecycle`, `namespace` (tag namespaces); `--meta-keys`
  lists the top-level meta keys with counts (which vocabulary actually
  exists). Browse before you query: agents stop guessing filter strings
 .
- `ae sheet <refs…> | <full search filter surface> --out FILE [--cols N]
  [--thumb PX]` — Pillow contact sheet, each cell labelled
  `#asset_id + license + basename`; ids go straight back into `get` /
  `checkout`. Non-raster sources (svg, missing files) get a placeholder
  cell. With no refs, the FULL search filter surface applies
  (`sheet --query X --media` used to die on unrecognized
  arguments while `sheet --query X` mixed docs into the sheet).
- `ae preview <ref> [--open]` — path + dims + rights + tags of one asset.
- `ae checkout <refs…> --to DIR [--credits CREDITS.md] [--work ID]
  [--role reference] [--link copy|hardlink|move] [--purpose S]
  [--session UID] [--require-rights]` — the reverse of `import`: copies
  (default) assets out and appends a Markdown credits row per checkout
  (file/title/license/credit/asset_id/sha256/timestamp; a rights gap
  writes `⚠ no license recorded` instead of a blank cell and is named
  in the result's `warnings`; `--require-rights` refuses
  the whole checkout BEFORE any file moves); `--work` records the
  consumption (the note carries the `--purpose`);
  `--session` pins the journal target. Re-checkout gets a `-2` name,
  never an overwrite.
- `ae tag bulk --from-file F` — batch tag add from a jsonl
  (`{ref|refs, tags, ns?}` per line; `ns` applies to BARE tags —
  `"seal"` + `ns:subject` stores `subject:seal`; an ALREADY-prefixed
  name with `ns` strips the prefix — idempotent). `added`
  counts the real attachment delta (a re-run adds 0). "95 photos need
  subject:* tags" was 95 commands; this is one file, one commit.
  The MCP tag tool takes the same file via `file`.
- `ae report rights` — rights coverage: assets/with_rights/
  coverage_pct + by_license + missing_by_category (symmetric with
  `report uncurated`. `ae report synonyms` — the vocabulary
  maintenance report: every SYNONYMS/synonyms.json term with 0 hits in
  THIS db (the `--expand` advice is only as good as the table's
  coverage. `ae tags --limit N` (default 200, 0 = all).
  `ae works report <id> --with-assets` — the part detail (id/role/
  note/path/license) in one shot.
- `ae export-okf [--root R] [--only-tagged] [--out DIR]` / `ae adopt-okf
  BUNDLE [--overwrite]` — OKF description-layer mirror: one `.md` per asset
  (`type: Asset`, title/description/tags/resource/sources[]←rights/
  status←lifecycle) + an `index.md` navigation page built from facet
  counts. **The DB stays the source of truth** — OKF is a mirror for
  exchange and for humans/agents to read. Adopt finds files RECURSIVELY
  and parses `|`/`>` block scalars properly. Idempotent
  via `meta.okf = {"sha", "desc_written"}`: description → `texts.body`
  only when the body is empty (never clobbers extracted text);
  `--overwrite` lets a maintained bundle replace existing descriptions,
  and the state dict keeps a desc-skipped file reprocessable;
  an **echo** (desc == body, or the export's fold+300-char truncation of
  it) is not an edit — `--overwrite` on a full export rewrites only real
  edits, never truncating bodies (quoted scalars round-trip through
  `_unquote`); non-empty skips are counted (`skipped_nonempty`); tags →
  manual tags, counted NEW-only with the split-aware norm.
- DB resolution: `--db` > `AE_DB` > the config
  (`<config dir>/config`, `db = <path>`; config dir = `$XDG_CONFIG_HOME`
  or `~/.config`, then `asset-engine/`) > walk-up repo root
  (`pyproject.toml` + `data/assets.db`). None found → clean error;
  **only `ae init` creates a DB** (no more silent `./data/assets.db`
  from a random cwd). a config db that is missing, foreign
  (no `roots` table), or a TEMP db with 0 assets — the trust incident:
  a manual `init --db ./t.db` from /tmp persisted and every command on
  the machine searched an empty db — falls back to walk-up with a
  stderr warning; a temp db WITH assets or a fresh empty db warns and
  keeps — and the soft warning rides the STRUCTURED output:
  `warnings` on every `--json` payload, search `hints[1:]`, and a
  checkout-DB comparison when it is ≥10× larger ("config db has 2
  assets; checkout db … has 32476 — pass --db or fix the config").
  `ae init` names an overwrite (`old → new`). `ae doctor`
  (CLI + MCP): db_path + resolution source, `db_candidates`
  (each resolution source's path + asset count), roots with
  location counts, assets/locations, curated coverage, FTS drift,
  last_seen, config contents, shim status, and `profile` — which
  profile file is active (`--profile` vs `AE_PROFILE`) and whether it
  loads; a broken profile fails every command with exit 2 **except**
  doctor, which reports it (`valid: false` + the error, vocabulary
  degraded to `{"error": …}`).

## Formats registry (`asset_engine/formats.py`)

One `Format(kind, subtype, category, text, markup, dhash, ebook,
extractor, mime)` per extension; **every** ext-set in the engine derives
from it (`rules.*_EXTS`, `KIND_BY_EXT`, `extract.TEXT_EXTS/MARKUP_EXTS`,
`near.IMAGE_EXTS`) — single source, no drift. Extractors are pure
`(abspath) -> {width, height, duration_ms, mime, format, text_body}`;
DB writes only ever happen in `extract_asset`. Native extractors: Pillow
dims, mp4 boxes, mp3 frames, wav RIFF, flac STREAMINFO, ogg pages, SMF
(midi duration + FF 01/03/05 text events), svg root dims/viewBox, ipynb
cells. `MIME_OVERRIDES` fixes mimetypes' wrong guesses (.ts etc.).

**Adding a format (checklist):**

1. `formats.py`: one `register([...], Format(...))` line (subtype declared
   — never the bare ext; code formats need `text=True`).
2. Body/dims/duration? Pick an existing extractor or add a pure function
   and `register_extractor(name, fn)`.
3. Run the B.4 guards (`pytest tests/test_formats.py::test_registry_guards`
   covers well-formedness, derived-set equality, no bare-ext subtype) and
   the text-row guard (`test_text_exts_get_texts`). If the format is a
   render container, keep `formats.RENDER_EXTS` pinned by
   `test_render_exts_set` (The flag once silently widened it 4 → 7).
4. Third-party/heavy formats stay L0: external tool → `ae annotate
   --text-file` / `ae import` / `ae relate`. L2 drop-ins: `formats.d/*.py`
   (package dir or `$AE_FORMATS_D`) calling `register`/`register_extractor`;
   import failures are skipped at load, call failures land in
   `meta.extract.error`.
5. Backfill: extraction only runs on new/changed files — existing assets
   get the new format via `ae scan --reextract` (re-runs extractors on
   unchanged files; a clean re-run clears stale `meta.extract.error`).

## Agent workflow (fetch / deposit)

**Fetch.** `search` → `get --json` (rights/lifecycle/locations) → `path` →
copy/hardlink from the primary location. Record consumption: `works add
<title> --kind project` + `works part add <id> <ref> --role reference`;
`checkout --work <id>` additionally writes a `used_for <date> -> <dir>`
note into the work part, and `works report <id>` shows the per-role
coverage (slots). **External supply**: when the hints say
the corpus lacks the subject (`media_hits: 0` + fetch guidance),
`ae fetch --query <terms> [--limit N] [--out DIR --root R] [--license L]
[--credit C] [--work ID]` searches Wikimedia Commons (generator=search +
imageinfo), downloads the thumb at a standard width (1280/960/500/330,
nearest snaps) into a sha256-URL cache with a real UA + 429/5xx backoff,
then imports with per-file rights (imageinfo extmetadata or forced) + a
provenance row (`harvested_by='ae fetch'`, source url). Not a crawler:
one source, search → fetch → import; `--root`/`--out` follow the import
contract (out_dir under the root).

**Deposit.** Triage first (SKILL.md §Deposit triage), then plan:
`ae import <files…> --root <R> --dry-run` prints the per-file plan
{src, dest, kind, category, sha256, dedupe, status} without touching disk
or DB — show the user keep/drop, then execute. After user review:
`works add` once, then `ae import <files…> --root <R> [--to <reldir>]
--work <id> [--role …] [--tag …] [--topic …] [--license …] [--credit …]
[--report <deposit.json>] [--dropped <list.json>]`. Role vocabulary:
generator/asset/source/licence/doc; default `asset`. Per file: sha256
dedupe first (`already_present` — metadata still applies, item says
`metadata_applied`; `--link move` relocates; dry-run says `would_relocate`);
destination `--to` (root-contained) > work `dir` > `<root>/imports/<work-slug>`;
`.aeignore`-checked (`--force` overrides); hardlink (default) / copy / move;
then the scan pipeline + metadata. Directories need `--recursive`, which
FLATTENS by default; `--keep-tree` preserves the walked structure under the
destination (same-name files in different subdirs stop colliding).
`--report` writes the deposit record; `--dropped` (agent-written JSON list
of {path, bytes, reason, license?, …} — what was deliberately left out) is
merged into it, so the user reviews drops too. MCP `import` carries the
same flags (`dropped` as an array argument).

## MCP server

Newline-delimited JSON-RPC 2.0 over stdio, protocolVersion `2024-11-05`.
20 tools: `scan`, `search` (same `{rows, hints, media_hits, hero_hits,
db_path, assets, ms, stats}` shape as the CLI; 14 top-level params — query/
kind/tags/media/hero/curated/license/publishable/expand/exact/any/
limit/offset/max_ms — plus a `filters` object carrying the rarer
surface (category/tag_ns/tag_not/exclude_kind/subtype/topic/project/
root/status/lifecycle/rating_min/min_bytes/max_bytes/has_dims/
substring/diverse/diverse_threshold/diverse_stem/subject/
min_width/max_width/min_height/max_height/orient/era/medium/
vec_k/vec_model; unknown filter keys error). Payloads come from
`service.py` — the server imports no cli private), `recommend` (the
recommendation ladder: engine recall → R0 rules (per-path quotas,
first-path-wins attribution) → house render (25+none, seeded shuffle) →
letter readout when routed → recommend event when a session is open;
`model`: auto|r0|v0|none|shadow; `exclude`: structured predicates
engine-enforced, free text prompt-only; `include_superseded` lifts the
lifecycle exclusion; `interleave` runs the team-draft experiment (coin
off); `vec`/`vec_model` the vector-recall quota (the v2 tier); response
carries `abstain_raw` (uncalibrated) + `path_mix`; same shape as
`ae recommend --json`), `get`, `tag` (add/remove + alias_/parent_
actions + `bulk`
(file: a jsonl of {ref|refs, tags, ns?} lines)), `rate`,
`relate`, `annotate` (meta | text_file), `works` (list/show/add/
`part_add/merge), `import` (+ `session` journal target + `allow_closed`),
`optimize_report`, `optimize_apply`, `stats`, `export_sidecars`, `db`
(info | reindex_fts | check_fts | gc), `similar` (find-similar
over the cached dHash pairs: seed mode enumerates only the
seed's 8 buckets, same pairs as full mode filtered to the seed),
`doctor` (the same payload as `ae doctor --json`), `fetch`
(the Commons adapter, + `session`), `session` (
the journal: open(+allow_multiple+test+synthetic)/note/close/annotate
(+event+test/no_test+synthetic/no_synthetic) write; list/show(+all)/
assets/touched/find/gaps/export(+cap) read; strict refs; a mid-session
relate stamps `relations.source='session'`), `vec` (the v2 embedding-recall tier:
info — models/coverage/active + the embedder in play + `text_ver`/
`embedder_rev`/`stale` per model and the embedded-text composition
(median path/tags/desc sizes — "semantics or filenames" answerable);
search — pure vector search, no FTS; building is CLI-only,
`ae vec build` — every row stamped with its generation, a different
generation under one label REFUSES without `--rebuild`; weights are
LOCAL-ONLY (no HF-id fallback; the worker runs hub-offline), the doc
text is root-relative (the index is portable), and queries can carry
the bge-m3 retrieval instruction — `AE_VEC_QUERY_PREFIX`, default
EMPTY: the A/B on the journal's 14 real purposes measured bare queries
at ~1.5x the instructed recall on catalog-style docs, so the official
instruction is an opt-in lever, not the default).
`tools/call` → `{content:[{type:"text", text:<json>}]}`; tool errors →
`isError:true`; **unknown argument keys → `isError`**; unknown method →
`-32601`; bad JSON line → `-32700`. CLI-only commands (no tool): root/init/
tags/path/adopt/infer-relations/collections/report/stats-sidecars/export/
import-sidecars/sheet/journal (purge = retention; the operator's surface).

```json
{"mcpServers": {"asset-engine": {"command": "uv", "args": ["run", "--project",
  "/path/to/asset-engine", "ae", "mcp"],
  "env": {"AE_DB": "/path/to/asset-engine/data/assets.db"}}}}
```
