# Contract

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
  (equality), `root` (has a location under), `license` (rights),
  `rating_min`/`min_bytes`/`max_bytes` (range), `has_dims`, `publishable`.
- Tags: repeated `--tag` = AND; `--tag-not` = NOT EXISTS; `--tag-ns NS`
  constrains bare tags to NS. Namespaced tags (`style:gothic`) match on
  namespace+norm; a bare tag matches any namespace. `tag_aliases` resolve.
- Free text (`--query`): per whitespace term, len≥2 → FTS5 probe
  (`"term"*` prefix; CJK runs tokenize whole; tokenizer
  `unicode61 remove_diacritics 2` — this sqlite build registers unicode61,
  not unicode64, same family); probe hits AND-combine into one `MATCH`. Probe misses or <2-char terms become LIKE conditions
  (`%term%`, escaped) against `locations.path` and `texts.body` — **ANDed**,
  never unioned: a term that exists nowhere filters everything out. bm25
  ranking; snippets from `texts.body` for the final page only.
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
`--tag <alias>` / `--tag-not <alias>` match the target's assets (R5-1/R5-2).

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

`works` kinds: book | topic | project | series (`dir` unique). `work_parts`
roles: `source` (ebook) · `original_md` · `translation` · `figure` ·
`render` · `draft` · `supplement` (book-dir conventions fill these at
`adopt-listscan`); project consumption uses free-text roles like `reference`.
Relation types: `generated-by` · `version-of` (src newer → dst older) ·
`translation-of` (zh → original) · `part-of` (part → work representative) ·
`duplicate-of` (manual only) · `variant-of` · `source-of`.

## Near-duplicates (`report duplicates --near`)

Pillow dHash (8×8 gradient, 64-bit) cached in `assets.meta.dhash`. R5-5
shape: assets with an **identical** hash fold into `exact_groups`
(`{dhash, count, members[≤10], members_total}`) — never expanded into
C(n,2) pairs; near pairs are enumerated over unique-hash representatives
with cross-bucket dedupe, counted as they go (`total_pairs`, pre-
truncation), and the closest `limit` are kept in a bounded heap. Output:
`{images, hashed, cached, unreadable, threshold, exact_groups,
exact_group_assets, candidate_pairs, total_pairs, oversized_buckets,
pairs, truncated}`. Candidates, never decisions.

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
   `test_render_exts_set` (R7-1: the flag once silently widened it 4 → 7).
4. Third-party/heavy formats stay L0: external tool → `ae annotate
   --text-file` / `ae import` / `ae relate`. L2 drop-ins: `formats.d/*.py`
   (package dir or `$AE_FORMATS_D`) calling `register`/`register_extractor`;
   import failures are skipped at load, call failures land in
   `meta.extract.error` (R6-3).
5. Backfill: extraction only runs on new/changed files — existing assets
   get the new format via `ae scan --reextract` (re-runs extractors on
   unchanged files; a clean re-run clears stale `meta.extract.error`).

## Agent workflow (fetch / deposit)

**Fetch.** `search` → `get --json` (rights/lifecycle/locations) → `path` →
copy/hardlink from the primary location. Record consumption: `works add
<title> --kind project` + `works part add <id> <ref> --role reference`.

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
14 tools: `scan`, `search`, `get`, `tag` (add/remove + alias_/parent_
actions), `rate`, `relate`, `annotate` (meta | text_file), `works`
(list/show/add/part_add/merge), `import`, `optimize_report`,
`optimize_apply`, `stats`, `export_sidecars`, `db` (info | reindex_fts | gc).
`tools/call` → `{content:[{type:"text", text:<json>}]}`; tool errors →
`isError:true`; **unknown argument keys → `isError`**; unknown method →
`-32601`; bad JSON line → `-32700`. CLI-only commands (no tool): root/init/
tags/path/adopt/infer-relations/collections/report/stats-sidecars/export/
import-sidecars.

```json
{"mcpServers": {"asset-engine": {"command": "uv", "args": ["run", "--directory",
  "/path/to/asset-engine", "ae", "mcp"],
  "env": {"AE_DB": "/path/to/asset-engine/data/assets.db"}}}}
```