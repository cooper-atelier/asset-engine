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
  (`"term"*` prefix; CJK runs tokenize whole); probe hits AND-combine into
  one `MATCH`. Probe misses or <2-char terms become LIKE conditions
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
yet).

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
Live-location guard (`NOT EXISTS` a non-gone location). Dry-run first; output
shape `{collected, dry_run, days, rows, asset_ids?}`. A `version-supersede`
verdict (`ok ∧ superseded`) is never collected.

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

## Agent workflow (fetch / deposit)

**Fetch.** `search` → `get --json` (rights/lifecycle/locations) → `path` →
copy/hardlink from the primary location. Record consumption: `works add
<title> --kind project` + `works part add <id> <ref> --role reference`.

**Deposit.** The project's own report lists used + new assets. After user
review: `works add` once, then `ae import <files…> --root <R> [--to <reldir>]
--work <id> [--role …] [--tag …] [--topic …] [--license …] [--credit …]
[--report <deposit.json>]`. Per file: sha256 dedupe first (`already_present`
— metadata still applies, item says `metadata_applied`; `--link move`
relocates); destination `--to` (root-contained) > work `dir` >
`<root>/imports/<work-slug>`; `.aeignore`-checked (`--force` overrides);
hardlink (default) / copy / move; then the scan pipeline + metadata.
`--report` writes the deposit record. Directories need `--recursive`.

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