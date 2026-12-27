# Commands

Global conventions: `--json` on every read command; mutating commands confirm
via JSON output. `--db` works **before or after** the subcommand
(`ae --db X root list` ≡ `ae root list --db X`), or env `AE_DB`. Errors
(bad rule/root/filter, unresolved refs, bad relation type, rating out of
0..5, empty tag, non-object `--meta`, sqlite errors) exit **2** with
`error: …` on stderr — no tracebacks.

```text
ae init [--db …]
ae root add <name> <path> | root list | root remove <name> [--force]
ae scan [root…] [--all] [--rehash] [--reextract] [--limit N] [--json]
#  --reextract re-runs extractors on unchanged files (backfill); a full
#  corpus pass is minutes-scale (63k files ≈ 1 min)
ae adopt-manifest <manifest.jsonl> [--json]
ae adopt-listscan <list-scan.json> [--root NAME] [--json]
ae infer-relations [--rule NAME] [--dry-run] [--json]
ae search [--query T] [--tag T]… [--tag-ns NS] [--tag-not T]… [--category C] [--kind K]
          [--subtype S] [--topic T] [--project P] [--root R] [--license L] [--status S]
          [--lifecycle L] [--rating-min R] [--min-bytes N] [--max-bytes N] [--has-dims]
          [--publishable] [--curated] [--exclude-kind K] [--media] [--hero]
          [--substring] [--expand] [--exact] [--diverse]
          [--diverse-threshold N] [--diverse-stem] [--subject T]…
          [--min-width N] [--max-width N] [--min-height N] [--max-height N]
          [--orient portrait|landscape|square] [--era E] [--medium M]
          [--sheet FILE] [--cols N] [--thumb PX] [--limit N] [--offset N] [--json]
          # --media: photo/plate/image/vector/animation/video/font/music with the
          # x2 prior on CURATED hero rows (R17-1/R18-1) — and curated heroes
          # rank ABOVE uncurated ones (R21 P2-1); --hero: photo/plate/vector
          # only; --curated: tag ∨ description ∨ rating (R18-2);
          # --exact: FTS token match, no prefix wildcard (Francis ≠ Francisco);
          # the default DEMOTES prefix-only rows (×0.5 + why:substring, R21
          # P1-9; the demoted class orders by prefix-token length difference
          # and a term with prefix hits but no whole-word hits under the
          # filters gets the "top rows are prefix matches" hint, R22 N5);
          # --diverse: fold near-dups out in rank order on dHash OR shared
          # provenance OR relation edges (R21 P1-8); tag-overlap+stem folds
          # only with --diverse-stem (R22 N2 — a real corpus cannot tell
          # same-work crops from a figure series without user intent) — the
          # kept row carries also:[ids] (the sheet cell says "+N also");
          # --diverse-threshold: the dHash distance (default 5); the fold
          # window covers the offset and slices AFTER folding (stable
          # pages); --subject: the subject-namespace tag
          # filter; --license accepts comma-joined values;
          # --sheet: render the result page as a contact sheet (dims+why labels);
          # --json -> {rows, hints, media_hits, hero_hits, db_path, assets}
          # rows carry why ([tag:x, path, substring, uncurated, …]) + curated
          # + license/publishable/attribution_required + era/medium (R21);
          # hints[0] = db identity, hints[1:] = config-db warnings (R21 P0-4);
          # zero rows + a narrowing filter -> filter-diagnosis hint (R21 P1-1)
ae get <ref> [--json]
ae path <ref> [--json]
ae tags [--namespace NS] [--query T] [--asset <ref>] [--limit N] [--json]
          # --limit default 200 (0 = all)
ae tag add|remove <ref> <tag>… [--ns NS] [--note S] [--json]
ae tag bulk --from-file F [--json]  # jsonl: {ref|refs, tags, ns?} per line —
          # ns applies to BARE tags ("seal" + ns=subject stores subject:seal);
          # an already-prefixed name with ns strips the prefix (idempotent,
          # R22 N4); `added` counts the real attachment delta;
          # one file, one commit (R21 P1-6)
ae tag alias add <alias> <target> | alias remove <alias> | alias list [--json]
ae tag parent add <child> <parent> | parent remove <child> <parent> | parent list [--json]
ae rate <ref> <value> [--note S] [--json]
ae relate <src-ref> <dst-ref> <type> [--note S] [--force] [--json]
ae annotate <ref> --meta '<json>' | --meta-file <path> | --text-file <path> [--json]
ae works list [--kind K] | works add <title> [--kind project|episode] [--dir P] [--root R]
ae works show <id> | works part add <work-id> <ref> --role R [--position N] [--note S]
ae works merge <keep-id> <into-id> [--json]
ae works report <id> [--with-assets] [--json]
          # per-role part coverage (slots); --with-assets adds the part
          # detail (id/role/note/path/license) — R21 P1-7
ae collections list|add|remove | collections asset add|rm <coll-id-or-name> <ref> [--json]
ae session open [--project P] [--harness H] [--harness-session-id ID] [--purpose S]
          [--allow-multiple] [--json]
          # a second open for a project with one open errors naming the uid
          # (R21 P0-2); --allow-multiple is the parallel-agent escape
ae session note [<session>] <text> [--json]    # the 在储存之前做了什么 entry;
          # the first token is a session ref only when it resolves
ae session close [<session>] [--json]
ae session annotate [<session>] [--purpose S] [--note S] [--event ID] [--json]
          # --event fills an event's purpose_note (the gaps repair path,
          # R21 P0-3); a session --purpose also backfills its events
ae session list [--project P] [--since ISO] [--status open|closed] [--json]
ae session show [<session>] [--all] [--json]   # default: the active session;
          # read events hide unless --all (R21 P2-4)
ae session assets [<session>] [--json]
ae session touched <asset-ref> [--json]        # reverse: every journal entry
          # for one asset — which sessions, purposes, directions
ae session find <text> [--json]                # LIKE over purposes + notes
ae session gaps [--project P] [--since ISO] [--json]
          # the ask-user queue: sessions without purpose + deposit/extract
          # events without purpose_note — WITH the event detail, each line
          # printing its repair command (R21 P0-3); the filters bind
          # the whole purpose-less predicate (R22 N1)
          # import/checkout/get journal automatically (deposit/extract/read);
          # an explicit ref is STRICT (a bogus one errors, R21 P0-1);
          # resolution: explicit ref > AE_SESSION env > newest open
ae optimize report [--rule NAME]… [--json]
ae optimize apply <run-id> [--rule NAME]… [--action A]… [--quarantine-dir D] [--yes] [--json]
ae report duplicates [--limit N|--count-only|--near [--threshold N ≤7] [--all]]
          | orphans | missing | uncurated [--limit N] | rights | synonyms [--json]
          # rights: coverage + by_license + missing_by_category (R21 P1-2);
          # synonyms: vocabulary terms with 0 hits in THIS db (R21 P2-2)
ae stats [--json]
ae export [--format csv|jsonl|bibtex] [--root R] [--limit N] [--out FILE] [--json]
ae facets [--field category|kind|subtype|topic|project|tag|era|medium|license|
           root|status|lifecycle|namespace] [--meta-keys] [--limit N] [--json]
          # --meta-keys: top-level meta keys + counts (R21 P1-5)
ae sheet <refs…> | <full search filter surface> [--limit N]
         --out FILE [--cols N] [--thumb PX] [--json]
          # with no refs, every search filter applies (R21 P1-4)
ae preview <ref> [--open] [--json]
ae checkout <refs…> --to DIR [--credits CREDITS.md] [--work ID] [--role reference]
            [--link copy|hardlink|move] [--purpose S] [--session UID]
            [--allow-closed] [--require-rights] [--json]
          # rights gaps: warnings + "⚠ no license recorded" in CREDITS;
          # --require-rights refuses before any file moves (R21 P1-3);
          # --session pins the journal target (R21 P0-2); a ref onto a
          # closed session errors unless --allow-closed (R22 N3)
ae export-okf [--root R] [--only-tagged] [--out DIR] [--json]
ae adopt-okf BUNDLE [--overwrite] [--json]
ae similar <ref> [--threshold N] [--limit N] [--all] [--json]
ae export-sidecars [--root R] [--out DIR] [--dry-run] [--only-tagged] [--skip-kinds a,b] [--json]
ae import-sidecars [--root R] [--out DIR] [--dry-run] [--json]
ae db info | db reindex-fts [--json] | db check-fts [--json]
          | db gc [--days N] [--dry-run] [--json]
ae doctor [--json]                   # db identity + source, db_candidates
                                     # (each source's path + asset count, R21
                                     # P0-4), roots, counts, curated coverage,
                                     # FTS drift, config, shim, session stats
ae fetch --query T [--source commons] [--limit N] [--width N] [--out DIR]
        [--cache DIR] [--license L] [--credit C] [--role R] [--work ID]
        [--root R] [--purpose S] [--session UID] [--allow-closed] [--json]
          # Commons adapter: search -> cache + backoff -> import with
          # rights/provenance
ae init [--db PATH] [--no-save-config] [--json]   # saves db = <path> to
          # ~/.config/asset-engine/config (R17-3) so any dir resolves it
ae import <paths…> [--root R] [--to RELDIR] [--work ID] [--role R] [--tag T]…
          [--topic T] [--project P] [--license L] [--credit S]
          [--link hardlink|copy|move] [--report OUT] [--dropped FILE]
          [--recursive] [--keep-tree] [--dry-run] [--force] [--purpose S]
          [--session UID] [--allow-closed] [--json]
#  --recursive FLATTENS; --keep-tree preserves the walked structure.
#  --dry-run plans (no disk/DB writes); --dropped merges the agent's
#  drop list into --report. Default role: asset.
ae mcp
```

Notes:

- `ae get` prints (or `--json` dumps): asset row + all locations + namespaced
  tags (with source) + relations (both directions) + work membership + rights
  + provenance + texts head (500 chars) + meta.
- `root remove` refuses while the root has locations unless `--force` (force
  detaches locations + scan_state; the next scan re-hashes and relinks).
- `relate` validates the type against `RELATION_TYPES` (`--force` escapes).
- `report duplicates --near` is the dHash near-duplicate report: report-only
  candidates (Pillow dHash, cached in `assets.meta.dhash`), never decisions.
- `export` is a read-only snapshot (CSV header row / JSONL objects / BibTeX
  `@book` per active book work). `--out` writes the file and prints a
  summary; without `--json` it prints the formatted text.
- `import-sidecars` folds `.ae/*.json` mirrors back in: tags → manual tags,
  rating, rights. Corrupt JSON files are skipped.
- `annotate --text-file` writes/overwrites `texts.body` (SLM backfill) and
  refreshes FTS.
- `db gc --days N` collects `missing ∧ superseded` assets older than N days
  (negative days errors). Dry-run and real runs share one output shape:
  `{collected, dry_run, days, rows (per-table pre-check counts), asset_ids}`
  (asset_ids dry-run only).
- `report missing` splits `superseded` vs `truly_missing`.
- `report uncurated` is the curation coverage metric: total/curated/
  uncurated + coverage % + the uncurated mass by kind + samples. Curated =
  tag ∨ description (manifest/OKF/caption) ∨ rating (R18-2); hash-named
  bulk exports dominate the uncurated set.
- `ae session …` is the journal (P0): what moved, when, why. The import/
  checkout/get funnels record `deposit`/`extract`/`read` events
  automatically (the first two open a session implicitly, project = cwd;
  `read` records only when a session is already active). `--purpose` on
  import/checkout/fetch stamps the event's why at write time; `gaps` +
  `annotate` are the ask-user completion flow.
- `bin/ae` (repo shim): `uv run --project` — keeps your cwd, so relative
  `--db`/`--to`/`--credits`/`--out` land where you run them (R19-1);
  defaults `AE_DB` to the checkout's `data/assets.db` when nothing else
  is configured — `ae` works from any directory without `cd` or `ae init`
  having run here. A command that might write to the DB prints a one-line
  reminder on stderr (read-only commands stay quiet; an explicit `--db`
  silences it), so a stray `import` can't silently land in the checkout
  (R19-2).
- `ae init` accepts `--json`; the config it writes holds the **absolute**
  DB path (R19-4) — a hand-written relative `db = ./x.db` normalises
  against the cwd at read time.