# AGENTS.md — asset-engine agent contract

Headless data-asset management engine. Consumers are agents; the surface is one
core Python library + the `ae` CLI + a hand-rolled MCP stdio server. This file
is the primary consumer doc.

## Database

- SQLite (WAL, foreign keys on) at `data/assets.db` by default. Override with
  `--db` **before or after** the subcommand (`ae --db X root list` ≡
  `ae root list --db X`), or globally with env `AE_DB`. Roots are registered
  in the DB (`ae root add`) — no root env var.
- Every command opens (and migrates) the DB; `ae init` just creates it.
- **The DB is the source of truth.** Sidecars (`.ae/*.json`) are exported
  mirrors; agents write tags via CLI/MCP, never by editing sidecars.
- Schema **v2** tables: `assets` (sha256 UNIQUE identity) · `locations` (N
  paths per asset — hardlinks merge; **one live location per path**: an
  in-place content change supersedes the stale location and the old asset
  goes `status='missing'` when it loses its last location) · `scan_state`
  (resumable scan cache, committed every 500 files) ·
  `tags`/`asset_tags`/`tag_aliases`/`tag_parents` · `works`/`work_parts` ·
  `relations` · `rights` · `provenance` · `texts` (**incl. `body` — the text
  source of truth**) · `assets_fts` (**contentless** FTS5, index only,
  `rowid = asset_id`) · `collections`/`collection_assets` ·
  `optimize_runs`/`optimize_proposals` (case-keyed staging).
- FTS is maintained manually (no triggers): `scan` refreshes every file;
  tag writes (`tag add/remove`, `infer-relations`, `optimize apply`,
  `adopt-manifest`, `import`) call `search.refresh_fts` on the touched
  assets. `ae db reindex-fts` rebuilds the whole index from `texts.body`.
- FTS tokenizer: `unicode61 remove_diacritics 2` (CJK runs tokenize whole;
  exact + prefix match work; this sqlite build registers unicode61, not
  unicode64 — same tokenizer family). Code-file bodies are indexed with
  camelCase/snake_case identifier splits (`getTimeline` → `get timeline`).

## Ref resolution

Every mutating/reading command that takes an asset ref (`ae get`, `tag`,
`rate`, `relate`, `annotate`, `works part add`, `collections asset …`)
accepts, in order:

1. integer → `asset_id`
2. 64-hex → `sha256`
3. absolute path (matched against `locations.path`)
4. root-relative path (`book/fig/fig01.png`, `imports/…`)
5. a registered manifest id (stored as `assets.meta.manifest_id`)

Path lookups order by `is_primary DESC` — the primary location always wins.

`ae path <ref>` prints just the primary location path (the fetch shortcut:
resolve → copy from there).

## Commands

```text
ae init [--db …]
ae root add <name> <path> | root list | root remove <name> [--force]
ae scan [root…] [--all] [--rehash] [--limit N] [--json]
ae adopt-manifest <manifest.jsonl> [--json]
ae adopt-listscan <list-scan.json> [--root NAME] [--json]
ae infer-relations [--rule NAME] [--dry-run] [--json]
ae search [--query T] [--tag T]… [--tag-ns NS] [--tag-not T]… [--category C] [--kind K]
          [--subtype S] [--topic T] [--project P] [--root R] [--license L] [--status S]
          [--lifecycle L] [--rating-min R] [--min-bytes N] [--max-bytes N] [--has-dims]
          [--publishable] [--limit N] [--offset N] [--json]
ae get <ref> [--json]
ae path <ref> [--json]
ae tags [--namespace NS] [--query T] [--asset <ref>] [--json]
ae tag add|remove <ref> <tag>… [--ns NS] [--note S] [--json]
ae rate <ref> <value> [--note S] [--json]
ae relate <src-ref> <dst-ref> <type> [--note S] [--force] [--json]
ae annotate <ref> --meta '<json>' | --meta-file <path> [--json]
ae works list [--kind K] | works add <title> [--kind project] [--dir P] [--root R]
ae works show <id> | works part add <work-id> <ref> --role R [--position N] [--note S]
ae works merge <keep-id> <into-id> [--json]
ae collections list|add|remove | collections asset add|rm <coll-id-or-name> <ref> [--json]
ae optimize report [--rule NAME]… [--json]
ae optimize apply <run-id> [--rule NAME]… [--action A]… [--quarantine-dir D] [--yes] [--json]
ae report duplicates [--limit N|--count-only] | orphans | missing [--json]
ae stats [--json]
ae export-sidecars [--root R] [--out DIR] [--dry-run] [--only-tagged] [--skip-kinds a,b] [--json]
ae db info | db reindex-fts [--json] | db gc [--days N] [--dry-run] [--json]
ae import <paths…> [--root R] [--to RELDIR] [--work ID] [--role R] [--tag T]…
           [--topic T] [--project P] [--license L] [--credit S]
           [--link hardlink|copy|move] [--report OUT] [--recursive] [--force] [--json]
ae mcp
```

`--json` on every read command; mutating commands confirm via JSON output.
`ae get` prints (or `--json` dumps): asset row + all locations + namespaced
tags (with source) + relations (both directions) + work membership + rights +
provenance + texts head (500 chars) + meta.
Errors (bad rule/root/filter, unresolved refs, bad relation type, rating
out of 0..5, empty tag, non-object `--meta`, sqlite errors) exit **2** with
`error: …` on stderr — no tracebacks. `root remove` refuses while the root
has locations unless `--force` (force detaches locations + scan_state; the
next scan re-hashes and relinks). `relate` validates the type against
`RELATION_TYPES` (`--force` escapes). `ae db gc --days N` collects assets
that went missing via in-place supersede (`lifecycle='superseded'`) and are
older than N days — selection requires the live-location guard
(`NOT EXISTS` a non-gone location; flags alone are not trusted) and
compares `last_seen` in `now_iso()` format (R3-2). Dry-run and real runs
share one output shape: `{collected, dry_run, days, rows (per-table
pre-check counts), asset_ids}`; cascades cover locations/asset_tags/
work_parts/relations/rights/provenance/texts/collection_assets/
optimize_proposals, scan_state and FTS are deleted explicitly.
`report missing` splits `superseded` vs `truly_missing`.

## Query surface

- Facet filters: `category/kind/subtype/topic/project/status/lifecycle`
  (equality), `root` (has a location under), `license` (rights),
  `rating_min`/`min_bytes`/`max_bytes` (range), `has_dims`.
- Tags: repeated `--tag` = AND; `--tag-not` = NOT EXISTS; `--tag-ns NS`
  constrains bare (namespace-less) tags to NS. Namespaced tags
  (`style:gothic`, `role:render`, `value:ocr-candidate`) match on
  namespace+norm; a bare tag (`gothic`) matches any namespace.
  `tag_aliases` resolve on lookup.
- Free text (`--query`): per whitespace term, len≥2 → FTS5 probe
  (`"term"*` prefix; CJK runs tokenize whole under unicode61); probe hits
  AND-combine into one `MATCH`. Probe misses or <2-char terms become LIKE
  conditions (`%term%`, escaped `%`/`_`/`\`) against `locations.path` and
  `texts.body` — **ANDed** with the FTS terms, never unioned: a term that
  exists nowhere filters everything out (no silent OR degradation). `"`
  inside a term is doubled for the FTS string. bm25 ranking; snippets built
  in Python from `texts.body` for the final page only.
- Enum-ish filters validate up front: an unknown `--root`/`--category`/
  `--kind`/`--license`/… raises `error: unknown …` (exit 2) instead of
  returning an empty list.
- Default status filter: assets that lost their last location (in-place
  supersede / deletion) are ghosts — no path to open — so `search` excludes
  `status='missing'` unless `--status missing` is passed explicitly.
- Search returns ids+rows; `ae get <ref>` returns the full bundle (the
  Hydrus API split); `ae path <ref>` returns just the primary path.

## Source priority (tags & relations)

`manual (3) > rule (2) > manifest (1) > scan (0)`. A tag/relation written by
a stronger source is never downgraded by a weaker one; `ae tag add` /
`ae relate` (manual) always win; rule re-runs are idempotent.

## Optimize workflow

1. `ae optimize report` → run_id + proposals (state `proposed`) under a
   `kind='report'` run. Rules: `render-generated` (mp4 with a generated-by
   target → tag `role:render` + lifecycle `generated`), `render-orphan`
   (render-path asset, no generator → same + review flag), `version-supersede`
   (non-latest of a version chain → lifecycle `superseded` + tag
   `value:superseded-candidate`), `ocr-noise` (ocr-candidate, unsymbolized,
   unrated → tag `value:ocr-noise-candidate`), `generator-keep` (py that is a
   generated-by target → tag `role:generator` + lifecycle `active`),
   `unlocated-source` (works with no source part — report-only, the
   missing-source checklist).
2. Review: `sqlite3 data/assets.db "SELECT rule, action, payload, COUNT(*)
   FROM optimize_proposals WHERE run_id=<id> AND state='proposed'
   GROUP BY rule, action, payload"` (or `--json` summaries per rule).
3. `ae optimize apply <run-id> [--rule …] [--action …] [--yes]` → new
   `kind='apply'` run; proposals flip to `applied` (idempotent — already
   applied stay applied). Non-interactive without `--yes`: exits 2 with a
   hint (never `input()` EOF).
4. **Quarantine** (opt-in only): `render-generated`, `render-orphan` and
   `ocr-noise` also emit `action='quarantine'` proposals. They execute only
   when apply passes `--quarantine-dir D`: **every** location of the asset
   moves to `D/<root>/<relpath>` (hardlink twins included), location path +
   `note='quarantined'` update, lifecycle `quarantined`. Never deletes.
   Without the flag they stay `proposed` (`deferred_quarantine` in the
   summary); proposals whose files are gone everywhere stay proposed too
   (`skipped_gone`).

## Scan contract (read-only)

- `ae scan` never moves/renames user files. The only file-mutating operations
  in the engine are `optimize apply --quarantine-dir` and `ae import`
  (place-then-ingest; `--link move` is the only variant that leaves the
  source).
- Walk: `os.walk(followlinks=False)`; skip dirs `.git node_modules
  __pycache__ .venv venv .ts .TagStudio .ae thumbs` + `<root>/.aeignore`
  (gitignore-style, **file rules apply too**) + `.DS_Store`/`.aeignore`/
  `.gitignore`; zero-byte files skipped; dangling symlinks counted
  `unreadable`.
- `scan_state` (path → inode/size/mtime_ns/sha256) makes rescans resumable:
  unchanged files skip hashing; committed every 500 files, so interrupted
  scans resume mid-root.
- Identity: sha256. Hardlinks across roots collapse to one asset with N
  locations. `is_primary`: a location under a `library/` path segment (the
  curated copy) wins, else first inserted — no root-name hardcoding.
- Deleted files: missing-pass marks locations `note='gone'`, assets with no
  live location `status='missing'`.
- In-place content change: the path's location moves to the asset owning the
  new bytes (stale location deleted — one live location per path); the old
  asset goes `status='missing'` if it loses its last location, with
  `lifecycle='superseded'` (unless generated/quarantined) so "edited in
  place" stays distinguishable from "file lost" — and `ae db gc` can collect
  it. Counted in `summary.superseded`.
- Root self-heal: the scan_state fast path relinks `root_id` when a root was
  removed and re-added, so `--root` filters / sidecars / the missing pass
  recover on the next scan.
- Invariant (R3-1): a live (non-gone) location ⇒ `status='ok'` ∧
  `lifecycle≠'superseded'`. Maintained in both the hit fast path and the
  slow path — delete-then-restore, version rollback and import relocate all
  re-qualify the asset (superseded → active, `last_seen` bumped).

## Sidecar format (`ae export-sidecars`)

Per location under a root: `<out or <root>/.ae>/<root-relative path>.json`,
pretty-printed, allowlisted (TagSpaces cleanMetaData analog):

```json
{"asset_id": 123, "sha256": "…", "path": "…",
 "tags": {"tag": ["…"], "style": ["…"], "role": ["…"], "value": ["…"]},
 "rating": 4.0, "lifecycle": "active", "status": "ok",
 "relations": [{"type": "generated-by", "target_path": "…", "direction": "out"}],
 "work": {"title": "…", "role": "figure"},
 "rights": {"license": "…", "credit": "…", "attribution_required": false, "publishable": true},
 "note": "…"}
```

`direction` is `out` (asset is src) or `in` (asset is dst). Zero-byte /
missing / gone locations skipped. Re-export overwrites (mirror semantics).
Conservative options: `--dry-run` (counts only), `--only-tagged` (skip
untagged assets), `--skip-kinds code,font` (drop whole kinds).

## Works + derivative roles

`works` (book | topic | project | series; `dir` unique) with `work_parts`
roles: `source` (ebook) · `original_md` (chapter md) · `translation` (zh) ·
`figure` · `render` (manim mp4) · `draft` · `supplement`. Roles are filled
by book-dir conventions at `adopt-listscan` time. Relation types:
`generated-by` · `version-of` (src newer → dst older) · `translation-of`
(zh → original) · `part-of` (part → work representative asset) ·
`duplicate-of` (manual only) · `variant-of` · `source-of`.

## Agent workflow (fetch / deposit)

The engine serves two agent directions:

**Fetch (take assets).** `ae search` (facets/tags/FTS) → candidates with
paths → `ae get <ref> --json` for the full bundle → check `rights`
(publishable/license/attribution), `lifecycle` (generated/quarantined vs
active), `locations[is_primary]` (which copy to take) → `ae path <ref>` for
just the path → copy/hardlink from there. A project that consumes assets
records them as a work: `ae works add <title> --kind project` +
`ae works part add <work-id> <ref> --role reference` (free-text role;
conventional roles: source/original_md/translation/figure/render/draft/
supplement). Later agents find "what this project used" via
`ae works show <id>`.

**Deposit (put assets back).** The project's asset report (the agent's own
JSON/md in the project folder) lists what was used and what is new. After
the user reviews it: `ae works add <title> --kind project` (once), then
`ae import <new-files…> --root <R> [--to <reldir>] --work <id> [--role …]
[--tag …] [--topic …] [--project …] [--license …] [--credit …]
[--report <deposit-report.json>]`. Per file: sha256 dedupe first (an
already-present asset is reported `already_present` with its existing path —
nothing is placed twice, **but deposit metadata still applies to it**:
facets/tags/work part/rights are written and the item says
`metadata_applied`; `--link move` on a present file relocates it instead of
no-opping, status `relocated`); destination `--to` (root-relative,
containment-checked — `..` or an absolute path outside the root is an
error) > work `dir` (when under the root) > `<root>/imports/<work-slug>`;
the destination is checked against the root's `.aeignore` (a deposit into a
scanner-skipped dir would be half-tracked — `--force` overrides); placement
hardlink (default; falls back to copy cross-device) / copy / move.
**Hardlink warning:** the default shares the inode with the source file —
in-place edits to the source rewrite the corpus copy and supersede on the
next rescan; use `--link copy` for artifacts you will edit. Then the regular
scan pipeline (scan_state, extract, classify, FTS) + facet overrides +
manual tags + work part + rights. `--report` writes the deposit record
(items with src/dest/asset_id/sha/status/work/tags) — the artifact the user
reviews. Directories need `--recursive`.

Both directions work over MCP (same tools minus `path`).

## MCP server (`ae mcp`)

Newline-delimited JSON-RPC 2.0 over stdio, protocolVersion `2024-11-05`,
no SDK. 14 tools: `scan`, `search`, `get`, `tag`, `rate`, `relate`,
`annotate`, `works` (list/show/add/part_add/merge), `import`,
`optimize_report`, `optimize_apply`, `stats`, `export_sidecars`, `db`. Each
`tools/call` returns `{content:[{type:"text", text:<json>}]}`; tool errors →
`isError:true`; unknown method → `-32601`; bad JSON line → `-32700`. Client
registration example:

```json
{"mcpServers": {"asset-engine": {"command": "uv", "args": ["run", "--directory",
  "/path/to/asset-engine", "ae", "mcp"],
  "env": {"AE_DB": "/path/to/asset-engine/data/assets.db"}}}}
```

## Module map

| module | role |
|---|---|
| `db.py` | connect/migrate (v2), tag helpers (`ensure_tag`/`add_tag`/`remove_tag`/`tags_of`), `asdataclass` |
| `model.py` | dataclasses + `norm_tag` (NFC)/`split_tag`/`tag_display` + `SOURCE_RANK` |
| `scan.py` | walk + scan_state + sha256 + hardlink merge + supersede + missing pass + `.aeignore` |
| `extract.py` | Pillow dims, MP4/M4A box walk, MP3 frame walk, WAV RIFF, text bodies → `texts.body` |
| `classify.py` + `rules.py` | facet NULL-fill; starter TOPIC_RULES/subtype/tag rules kit |
| `adopt.py` | manifest + list-scan adoption; works/collections CRUD (`works_add`) |
| `relations.py` | generated-by / translation-of / version-of / part-of / ocr-hint |
| `search.py` | search + `resolve_ref` + `reindex_fts`/`refresh_fts` + `asset_bundle` + stats |
| `importer.py` | `ae import` — dedupe, place, ingest, metadata, deposit report |
| `optimize.py` | report/apply + quarantine |
| `sidecars.py` | `.ae/` export |
| `cli.py` / `mcp.py` | surfaces |

## Design provenance

Contracts extracted during development from: Hydrus (sha256 identity,
namespaced tags, headless API split), TagStudio (folder-library
sync/reconcile), Omeka-S (EAV store), TagSpaces (`.ts/` sidecars), OpenDam
(⚠ day-ahead market MILP — case-keyed staging pattern only), and the
author's own curation pipeline (the rules kit, manifest + list-scan
adoption). The per-system extraction notes lived in `docs/references/`
during development; the contracts they fed are documented above.