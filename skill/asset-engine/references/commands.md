# Commands

Global conventions: `--json` on every read command; mutating commands confirm
via JSON output. `--db` works **before or after** the subcommand
(`ae --db X root list` ≡ `ae root list --db X`), or env `AE_DB`.
`--profile FILE` (or env `AE_PROFILE`) extends the rule sets —
`[topics]`/`[dirs]`/`[hero]` on top of the built-ins; schema errors
carry file + line. Validation is eager on **every** command (a broken
profile fails all of them, not only the rule-using ones); `doctor` is
exempt — it reports the broken profile instead of dying. Errors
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
          [--any] [--max-ms N] [--vec K] [--vec-model M]
          [--min-width N] [--max-width N] [--min-height N] [--max-height N]
          [--orient portrait|landscape|square] [--era E] [--medium M]
          [--sheet FILE] [--cols N] [--thumb PX] [--limit N] [--offset N] [--json]
          # --vec K: the v2 recall tier — up to K cosine-top members join
          # the returned window (deduped, filter-applied; a full window
          # gives up its weakest tail); needs `ae vec build`
          # --media: photo/plate/image/vector/animation/video/font/music with the
          # x2 prior on CURATED hero rows — and curated heroes
          # rank ABOVE uncurated ones; --hero: photo/plate/vector
          # only; --curated: tag ∨ description ∨ rating;
          # --exact: FTS token match, no prefix wildcard (Francis ≠ Francisco);
          # the default DEMOTES prefix-only rows (×0.5 + why:substring;
          # the demoted class orders by prefix-token length difference
          # and a term with prefix hits but no whole-word hits under the
          # filters gets the "top rows are prefix matches" hint);
          # --diverse: fold near-dups out in rank order on dHash OR shared
          # provenance OR relation edges; tag-overlap+stem folds
          # only with --diverse-stem (a real corpus cannot tell
          # same-work crops from a figure series without user intent) — the
          # kept row carries also:[ids] (the sheet cell says "+N also");
          # --diverse-threshold: the dHash distance (default 5); the fold
          # window covers the offset and slices AFTER folding (stable
          # pages); --subject: the subject-namespace tag
          # filter; --license accepts comma-joined values;
          # --sheet: render the result page as a contact sheet (dims+why labels);
          # --any: OR-combine the terms (a long natural-language query
          # AND-combined returns 0 rows when no single row holds every term);
          # --max-ms: the slow-query budget — past it, a LIKE-tier body scan
          # (CJK/--substring fallback) says so in a hint;
          # CJK terms with >=2-char runs ride the v5 body-bigram index
          # (MATCH first, the body LIKE demoted to drift diagnostics);
          # --json -> {rows, hints, media_hits, hero_hits, db_path, assets, ms}
          # rows carry why ([tag:x, path, substring, uncurated, …]) + curated
          # + license/publishable/attribution_required + era/medium +
          # score (2dp) + score_parts (bm25_body/bm25_bigram/bm25_desc/prior);
          # hints[0] = db identity, hints[1:] = config-db warnings;
          # zero rows + a narrowing filter -> filter-diagnosis hint;
          # zero rows + every term having hits alone -> AND-kill hint (--any)
ae get <ref> [--json]
ae path <ref> [--json]
ae tags [--namespace NS] [--query T] [--asset <ref>] [--limit N] [--json]
          # --limit default 200 (0 = all)
ae tag add|remove <ref> <tag>… [--ns NS] [--note S] [--json]
ae tag bulk --from-file F [--json]  # jsonl: {ref|refs, tags, ns?} per line —
          # ns applies to BARE tags ("seal" + ns=subject stores subject:seal);
          # an already-prefixed name with ns strips the prefix (idempotent);
          # `added` counts the real attachment delta;
          # one file, one commit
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
          # detail (id/role/note/path/license)
ae collections list|add|remove | collections asset add|rm <coll-id-or-name> <ref> [--json]
ae session open [--project P] [--harness H] [--harness-session-id ID] [--purpose S]
          [--allow-multiple] [--test] [--synthetic] [--json]
          # a second open for a project with one open errors naming the uid
          #; --allow-multiple is the parallel-agent escape; --test marks a
          # verification session (the probe/export/backtest exclude it);
          # --synthetic marks a SIMULATED one (the virtual user — same
          # exclusions: never the gate, the dev/holdout split, or the
          # promotion count)
ae session note [<session>] <text> [--json]    # the 在储存之前做了什么 entry;
          # the first token is a session ref only when it resolves
ae session close [<session>] [--json]
ae session annotate [<session>] [--purpose S] [--note S] [--event ID]
        [--test] [--no-test] [--synthetic] [--no-synthetic] [--json]
          # --event fills an event's purpose_note (the gaps repair path,
          # 3); a session --purpose also backfills its events; --test /
          # --no-test mark or clear the verification flag; --synthetic /
          # --no-synthetic the simulated mark
ae session list [--project P] [--since ISO] [--status open|closed] [--json]
ae session show [<session>] [--all] [--json]   # default: the active session;
          # read events hide unless --all; recommend events carry their
          # resolution (status / accepted ids / negatives count)
ae session assets [<session>] [--json]
ae session touched <asset-ref> [--json]        # reverse: every journal entry
          # for one asset — which sessions, purposes, directions
ae session find <text> [--json]                # LIKE over purposes + notes
ae session gaps [--project P] [--since ISO] [--json]
          # the ask-user queue: sessions without purpose + deposit/extract
          # events without purpose_note — WITH the event detail, each line
          # printing its repair command; the filters bind
          # the whole purpose-less predicate
          # import/checkout/get journal automatically (deposit/extract/read);
          # an explicit ref is STRICT (a bogus one errors);
          # resolution: explicit ref > AE_SESSION env > newest open
ae session export --for-train [--out FILE] [--project P] [--since ISO]
        [--format jsonl|startlux] [--include-unresolved]
        [--include-synthetic] [--cap N] [--json]
          # the ladder's training-data builder: the STORED renders, soft
          # targets over the batch-accepted letters, negatives, the R0
          # control vector. Accepted-only by default (superseded/miss/
          # pending windows carry all-zero targets; --include-unresolved
          # ships them for eval/audit); newest --cap (default 20) per
          # session, the victims reported as dropped_by_cap; test
          # sessions excluded. --include-synthetic is the SIM's own
          # export (its virtual users are its training data) — the real
          # library never passes it. The startlux envelope carries the
          # target under both `targets` (the trainer's key) and `target`
          # (the audit copy), plus kernel_ver/prompt_template_hash

ae journal purge --before ISO [--project P] [--dry-run] [--json]
          # retention: events created before the stamp die (sessions
          # stay); --for-train files are the operator's rm
ae recommend <query> | --query Q [--k N ≤25] [--model auto|r0|v0|none|shadow]
        [--session UID] [--project P] [--exclude orient=square|tag:X|
        subject:X|license=X|kind=X|media]… [--explore N] [--seed N]
        [--kind K] [--tags T]… [--media] [--hero] [--curated] [--license L]
        [--publishable] [--expand] [--any] [--exact] [--substring]
        [--vec K] [--vec-model M]
        [--include-superseded] [--interleave] [--json]
          # the ladder: engine recall -> R0 (RRF + gated reuse + per-path
          # quotas) -> house render (25 candidates + none, seeded shuffle)
          # -> letter readout when routed -> recommend event when a
          # session is open. --exclude tag:/subject: is engine-enforced
          # EXCLUSION (tag_not); free-text exclusions are prompt-only.
          # --include-superseded lifts the lifecycle exclusion (a purpose
          # naming a version WANTS the superseded render); --interleave
          # runs the team-draft experiment (coin off for the call).
          # The ε-coin control arm (10%, seed recorded) makes R0 serve +
          # the model shadow-score on some calls — `arm` rides the event.
          # An implicit attach that crosses projects warns (pass --session
          # to override)
ae model [--json]                   # the ladder's state: model dir + source,
          # letter-id pin, route + reason, the counters behind it
ae optimize report [--rule NAME]… [--json]
ae optimize apply <run-id> [--rule NAME]… [--action A]… [--quarantine-dir D] [--yes] [--json]
ae report duplicates [--limit N|--count-only|--near [--threshold N ≤7] [--all]]
          | orphans | missing | uncurated [--limit N] | rights | synonyms [--json]
          # rights: coverage + by_license + missing_by_category;
          # synonyms: vocabulary terms with 0 hits in THIS db
ae stats [--json]
ae export [--format csv|jsonl|bibtex] [--root R] [--limit N] [--out FILE] [--json]
ae facets [--field category|kind|subtype|topic|project|tag|era|medium|license|
           root|status|lifecycle|namespace] [--meta-keys] [--limit N] [--json]
          # --meta-keys: top-level meta keys + counts
ae sheet <refs…> | <full search filter surface> [--limit N]
         --out FILE [--cols N] [--thumb PX] [--json]
          # with no refs, every search filter applies; a session journals
          # the look (op=sheet, deduped on query+filters)
ae preview <ref> [--open] [--json]  # a session journals every look (op=preview)
ae checkout <refs…> --to DIR [--credits CREDITS.md] [--work ID] [--role reference]
            [--link copy|hardlink|move] [--purpose S] [--session UID]
            [--allow-closed] [--require-rights] [--json]
          # rights gaps: warnings + "⚠ no license recorded" in CREDITS;
          # --require-rights refuses before any file moves;
          # --session pins the journal target; a ref onto a
          # closed session errors unless --allow-closed
ae export-okf [--root R] [--only-tagged] [--out DIR] [--json]
ae adopt-okf BUNDLE [--overwrite] [--json]
ae similar <ref> [--threshold N] [--limit N] [--all] [--json]
ae vec build [--model NAME] [--limit N] [--batch N] [--max-len N]
         [--text-chars N] [--rebuild] [--prune] [--timeout N] [--json]
          # the v2 embedder: embed every asset the model lacks
          # (incremental — a rescan adds assets, the next build fills
          # them); commits per batch, an interrupted build resumes.
          # Rows carry text_ver/embedder_rev/max_len; a build finding
          # rows of a DIFFERENT generation under the same label
          # refuses without --rebuild. Weights are local-only (no
          # HF-id fallback; the worker runs hub-offline)
ae vec info [--json]                 # the asset_vecs table: models,
          # coverage, the active model, the embedder in play,
          # text_ver/embedder_rev/stale per model, and the embedded-
          # text composition (median path/tags/desc sizes + the share
          # of assets with a description)
ae vec search --query Q [-k N] [--model M] [--json]
          # PURE vector search (no FTS — the diagnostic shape)
ae export-sidecars [--root R] [--out DIR] [--dry-run] [--only-tagged] [--skip-kinds a,b] [--json]
ae import-sidecars [--root R] [--out DIR] [--dry-run] [--json]
ae db info | db reindex-fts [--json] | db check-fts [--json]
          # check-fts: per-tag drift + row delta for assets_fts AND the
          # desc/body bigram indexes (rows/expected/missing + sample)
          | db gc [--days N] [--dry-run] [--json]
ae doctor [--json]                   # db identity + source, db_candidates
                                     # (each source's path + asset count), roots, counts, curated coverage,
                                     # FTS drift (assets_fts + desc/body bigram indexes), config, shim,
                                     # session stats, vocabulary (0-hit terms + zero-hit topic rules),
                                     # profile state (path / source / valid, error on a broken file),
                                     # the ladder's route + counters, the coverage probe (DUAL:
                                     # coverage_recall — the gate — + coverage_slate, test sessions
                                     # excluded), the journal-hygiene audit (abs-path events,
                                     # no-op scans, test sessions, over-cap sessions, oldest event)
                                     # and the vec tier (embedded/total, model, dim, MB)
ae report synonyms [--json]          # the same vocabulary count: dead terms,
                                     # zero-hit topic rules, the active profile
ae fetch --query T [--source commons] [--limit N] [--width N] [--out DIR]
        [--cache DIR] [--license L] [--credit C] [--role R] [--work ID]
        [--root R] [--purpose S] [--session UID] [--allow-closed] [--json]
          # Commons adapter: search -> cache + backoff -> import with
          # rights/provenance
ae init [--db PATH] [--no-save-config] [--json]   # saves db = <path> to
          # ~/.config/asset-engine/config so any dir resolves it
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
  tag ∨ description (manifest/OKF/caption) ∨ rating; hash-named
  bulk exports dominate the uncurated set.
- `ae session …` is the journal: what moved, when, why. The import/
  checkout/get funnels record `deposit`/`extract`/`read` events
  automatically (the first two open a session implicitly, project = cwd;
  `read` records only when a session is already active). `--purpose` on
  import/checkout/fetch stamps the event's why at write time; `gaps` +
  `annotate` are the ask-user completion flow.
- `bin/ae` (repo shim): `uv run --project` — keeps your cwd, so relative
  `--db`/`--to`/`--credits`/`--out` land where you run them;
  defaults `AE_DB` to the checkout's `data/assets.db` when nothing else
  is configured — `ae` works from any directory without `cd` or `ae init`
  having run here. A command that might write to the DB prints a one-line
  reminder on stderr (read-only commands stay quiet; an explicit `--db`
  silences it), so a stray `import` can't silently land in the checkout
 .
- `ae init` accepts `--json`; the config it writes holds the **absolute**
  DB path — a hand-written relative `db = ./x.db` normalises
  against the cwd at read time.