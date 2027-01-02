---
name: asset-engine
description: Search, tag, and curate local file assets with the asset-engine CLI (ae) or its MCP server. Use when the user asks to find files by content or tag, tag/rate assets, ingest files into a root, run optimize reports/applies, or manage works and collections.
---

# asset-engine

Headless local data-asset management engine: sha256 identity, N locations per
asset (hardlinks collapse), namespaced tags with source priority, works,
relations, rights, FTS5 search, proposal-based optimize. Roots are any
directories the user registers. The DB (`data/assets.db`) is the source of
truth; `.ae/*.json` sidecars are exported mirrors.

**Read `references/commands.md` for the full command table,
`references/contract.md` for the semantics (refs, query, priorities,
sidecars, works, MCP), `references/pitfalls.md` before anything unusual.**
From a directory other than the engine repo, invoke via the shim
`<engine-path>/bin/ae …` or `uv run --project <engine-path> ae …` (or
connect the MCP server) — NOT `uv run --directory`: `--directory` chdirs
into the checkout, so relative `--to`/`--credits`/`--out` would land
inside the engine repo. The `no database found` error prints
the exact command for your checkout, and `uv tool install -e
<engine-path>` gives a global `ae`.

## Hard rules

1. Every read command takes `--json`; after every write, verify with
   `search --query …` or `get` — never trust the write alone.
2. The DB is the source of truth. Never hand-edit `.ae/*.json` to change the
   engine — write tags via `tag add`/MCP. (The exception: an *external tool*
   edited sidecars and you run `ae import-sidecars` to fold them back.)
3. `scan` only reads user files. The only file-moving operations are
   `optimize apply --quarantine-dir` and `ae import` (`--link move` being
   the only variant that leaves the source).
4. Default `search` hides `status='missing'` (versions superseded in place).
   To see them: `--status missing` explicitly.
5. `import` defaults to `hardlink` — the corpus copy shares the inode with
   your source file, so in-place edits rewrite the corpus copy and supersede
   on the next rescan. Artifacts you will edit: `--link copy`.
6. `optimize`: `report` → review proposals per rule/action → `apply <run-id>
   [--rule …] [--action …] --yes`. Quarantine executes only with
   `--quarantine-dir` and moves **every** location; nothing is ever deleted.
7. `db gc`: always `--dry-run` first. It collects `missing ∧ superseded`
   assets (in-place-edit demotions) older than `--days`. A
   `version-supersede` verdict (`ok ∧ superseded`) is *not* collectible and
   survives rescan — that's deliberate.
8. Relation types are a fixed vocabulary (`generated-by`, `version-of`,
   `translation-of`, `part-of`, `duplicate-of`, `variant-of`, `source-of`);
   anything else needs `--force`.
9. Tags normalize (NFC, lowercase, spaces→underscores); namespaces are
   `tag` (bare) / `style` / `role` / `value` / …; `manual > rule > manifest
   > scan` — a manual tag is never overwritten by a rule re-run.
10. Refs: integer asset_id · 64-hex sha256 · absolute path · root-relative
    path · manifest id. When in doubt, `ae path <ref>` shows what the ref
    resolves to.

## Recipes

**Recommend (the ladder)** — the decision-moment entry point. When a
session is open and you are about to pick material for a task, ask the
ladder instead of hand-querying:

```sh
ae session open --project <cwd> --purpose "the rose-window chapter" \
    --harness <agent>
ae recommend "玫瑰窗 gothic" --json          # or the MCP recommend tool
```

The engine recalls (FTS + bigram + priors), fuses with R0 (RRF over its
tiers + a reuse term gated by the project's history + per-path quotas),
renders 25 candidates + `none` (seeded shuffle — position-bias control),
reads the letters with the routed SLM when active, and journals a
`recommend` event: candidate set, served order, R0's control vector,
the rendered bytes, the readout's identity (`readout_ver`/
`letter_ids_hash`). Take from the top rows (`ae get` → `ae checkout`) —
the checkout **resolves** the event batch-aware (everything taken in the
window is accepted, the rest negatives). COST BUDGET: a routed call is
~8.6 s one-shot (the model load dominates) — **iterate and probe with
`--model r0` (~125 ms), spend v0 only at the decision moment** (a slot
you have actually narrowed down). `abstain_raw`/`none_probability` =
the model leans none — UNCALIBRATED until the v0.5 curve, a lean, not a
verdict — verify the query covers the corpus before trusting it
(`p_max`/`chance_corrected` ride the response and the event). Knobs:
`--model r0|v0|none|shadow` (force a rung / record both vectors),
`--exclude orient=square tag:nocturne subject:x 水印版` (`tag:`/`subject:`
= engine-enforced EXCLUSION — `tag_not`; free text = prompt-only, there
is no watermark tag), `--any`/`--expand` (the query-shape flags reach
the recall — a long natural-language query AND-combined returns 0 rows,
`--any` OR-combines), `--explore ε` (journal-unseen seats), `--seed`
(deterministic replay), `--query` (the positional's flag form), `--k`
(cap 25 + none), `--include-superseded` (a purpose naming a version
WANTS the superseded render), `--interleave` (the promotion-window
experiment — candidates arrive in team-draft order, the coin off; the
SKILL-level note: during such a window the served order differs from
the usual, do not read position as quality). The ε-coin control arm:
~10% of routed calls (seed recorded) R0 serves and the model
shadow-scores — `arm` rides the event; interleaving and the coin are
MUTUALLY EXCLUSIVE phases. `ae model` = the ladder's state; `ae doctor`
prints the route line + the DUAL coverage probe (recall = the gate,
slate = the reranker's ceiling) + the journal-hygiene audit. The
training pool: `ae session export --for-train` (the startlux envelope
carries the target under both `targets` and `target`, plus the render
identity). Verification sessions (`session open --test`) are excluded
from the probe and the export, as are SIMULATED ones (`--synthetic` —
the virtual user the v1 plan trains on: never the gate, the dev/holdout
split, or the promotion count; the sim's OWN export passes
`--include-synthetic`). Every recommend event carries the render
identity (`kernel_ver`/`prompt_template_hash`) — the trainer re-renders
with the same kernel the served prompt came from. The sim→LoRA
pipeline lives in the benchmark repo: `simulate_users.py` (the virtual
user) → `run_v1.py` (export → split → train) → `eval_recovery.py`
(recovery/calibration vs the known ground truth) → `learning_curve.py`
(the n-sweep).

**Find files** — browse before you query, media before text:

1. `ae facets --json` — what category/kind/topic/project/tag values exist
   (don't guess filter strings).
2. Look for material: `ae search --media --query <terms> --limit 20 --json`
   (`--media` = visual/audio kinds; photo/plate/vector rows with a
   curation signal — tag, description, or non-hash name — get the ×2
   prior so book figures and hash-named export caches stop burying real
   material; `--hero` narrows to hero kinds; `--curated`
   filters to tag ∨ description ∨ rating — the "someone looked at this"
   set; `media_hits`/`hero_hits` in the JSON count the FULL hit
   set, and the hint says which way to go: buried media →
   `--media`/`--hero`, zero media → the corpus lacks the subject, fetch
   externally). Chinese queries work (the v5 body-bigram index: MATCH
   first, no corpus-scale scan); a long natural-language question hits
   the docs holding its content words — AND-combining many terms instead
   returns 0 rows with the diagnosis saying so, then `--any` OR-combines;
   cross-language gaps: `--expand` ORs `rules.SYNONYMS` + tag aliases — extend via
   `~/.config/asset-engine/synonyms.json` (term → [synonyms]) or
   `ae tag alias add <alias> <target>`. `--tag <term>` with 0 media hits
   means either the index is stale (`ae db check-fts`) or the term has
   no coverage at all. rows carry `why` (tag:/path/body/desc/
   synonym/like — which field produced the hit) + `curated`; `hints[0]`
   names the db (`using db …`) — the environment is the first filter,
   `ae doctor` when it looks wrong; `--exact` for person names (Francis
   ≠ Francisco); `--diverse` folds near-dups out of the page;
   `--subject X` filters the subject namespace; `--min-width`/
   `--max-height`/`--orient`/`--license CC0,PD` are the style-pass
   filters. `--vec K` is the v2 recall tier — up to K bge-m3 cosine-top
   members join the window (deduped, filter-applied; `ae vec build`
   populates the table, `ae vec info` shows coverage) — the lever for
   when you suspect the corpus semantically HAS the material and the
   lexical indexes miss it.
3. Look at them: `ae sheet --query … --category photos --out /tmp/sheet.jpg
   --cols 6` — contact sheet with `#asset_id + license` per cell; ids go
   straight back into `get`/`checkout`. `ae search --query … --sheet
   candidates.jpg` does search + sheet in one step (cells gain a dims +
   why line). `ae preview <ref>` for one asset; `ae similar <ref>` for
   the seed's closest near-duplicate pairs (dHash, report-only — the
   find-similar entry).
4. Take: `ae get <id> --json` (rights/lifecycle/locations) →
   `ae checkout <id>… --to assets/… --credits CREDITS.md [--work <id>
   --role reference]` — copies out + the credits table + the work part.
   (`ae path <ref>` + cp is the manual fallback.)
5. Not in the library? Fetch externally, then deposit it back (below).
   And before starting any project: list what already exists —
   `ae works list`, the project's own `assets/` + manifests.

**Fetch from the web** — the engine's own adapter first:
`ae fetch --query <terms> --out <root>/fetch-out --root <R> [--limit N]
[--license L] [--credit C] [--work <id>]` — Commons search → thumb at a
standard width → sha256-URL cache + real UA + 429/5xx backoff → import
with per-file rights (imageinfo extmetadata or forced) + a provenance
row. Not a crawler. When you need more than Commons (archives, museums,
the open web), you call the API yourself and bring back URL + license
declaration — `curl -L <url> -o /tmp/x.jpg` →
`ae import /tmp/x.jpg --root <R> --license "CC BY-SA 4.0" --credit "<author/URL>"
--tag … [--work <id> --role source] --dry-run` → real. Rights/provenance
record automatically; sha256 dedupe skips what's already in.
Commons 429s are rate limits, not library gaps (agent feedback ③/④):
prefer Wikipedia REST `page/media-list/<title>` + `Special:FilePath`
(least throttled), use Commons `imageinfo` with `maxlag=3` and small
batches when you need per-file URLs, switch endpoints when one starts
throttling (`cirrussearch-too-busy`, 429), exponential backoff 1/2/4/8 s
+ jitter, a `User-Agent` header, and a sha256-of-URL cache of downloaded
files (skip the request when the cache has it). Small categories
(e.g. `Seals of the University of Paris`) are goldmines — all-PD sets.

**Caption hero assets (L0)** — no embeddings in the engine; semantic search
is external. A VLM/LLM pass over the visual heroes (photos/plates/svg):
caption each → `ae annotate <ref> --text-file <path>` (body → FTS) →
Chinese/free-text queries hit the photo. `ae export-okf` publishes the
description layer as OKF markdown for exchange; a maintained bundle comes
back with `ae adopt-okf BUNDLE --overwrite`. Variants of one hero:
`ae similar <ref>` (find-similar) instead of re-querying.

**Tag & curate** — `ae tag add <ref> <tag>… --ns <ns>` → `ae rate <ref> <v>`
→ verify (`ae tags --asset <ref>` / `search --tag …`). Aliases:
`ae tag alias add <alias> <target>`; parents: `ae tag parent add <child>
<parent>` (declarative).

**Tidy** — `ae optimize report --json` → review (`sqlite3 … GROUP BY rule,
action` or the `--json` per-rule summaries) → `ae optimize apply <run-id>
--rule … --yes` (add `--quarantine-dir <D>` to demote renders/OCR noise
physically) → `ae db gc --days 30 --dry-run` then real.

**Deposit a project** — `ae works add <title> --kind project` (once) →
`ae import <files…> --root <R> --dry-run` (show the plan) →
`ae import <files…> --root <R> --work <id> [--to <reldir>] [--tag …]
[--topic …] [--license …] --report <deposit.json> [--dropped <list.json>]`
→ hand the user the report JSON → record what the project *consumed* with
`ae works part add <id> <ref> --role reference`.

## Slot workflow

A project's material needs decompose into slots, and each slot has a
natural owner: **the engine carries the motif slots and states the gaps
honestly; external sources carry the entity slots; style is a manual
pass over dims/license; the contact sheet is where you decide.** Write
the plan as `needs.json` in the project folder and loop the slots:

```json
{
  "entities": [
    {"slot": "abelard",  "query": "Pierre Abelard",        "source": "commons"},
    {"slot": "avignon",  "query": "Palais des Papes Avignon", "source": "commons"}
  ],
  "motifs": [
    {"slot": "rose-window", "query": "rose window gothic", "media": true},
    {"slot": "seal",        "query": "seal", "tag": "subject:seal"}
  ],
  "style": {"orient": "portrait", "min_width": 800, "license": ["CC0", "PD"]}
}
```

1. **Motif slots** — with a session open, `ae recommend "<slot q>"
   --json` first (the ladder: recall → R0 → letter readout → your
   checkout resolves the event); without one (or when the route is
   `project-cold` and you want to browse), `ae search --media --query
   <q> --json`: read the `why` field per row (tag:/path/body/desc/
   synonym/like/substring — why this row, not just a score) and
   `curated`. Zero rows? Read the
   hints in order: a FILTER-DIAGNOSIS line means a narrowing filter
   (`--era`/`--orient`/`--publishable`/…) emptied the result — the
   filter, not the corpus. `media_hits: 0` + the fetch hint
   → the corpus lacks the subject; that is a SUPPLY gap, not a search
   failure — `--expand` will not save it (an expand line that says
   "added N variants — still 0 rows" agrees).
2. **Entity slots** — `ae fetch --query <q> --out <root>/fetch-out
   --root <R> --license <L> --credit <C>` (Commons adapter: cache +
   backoff + per-file rights/provenance), or the web-fetch recipe above
   + `ae import`. A slot empty from BOTH library and fetch: record it
   and move on.
3. **Style pass** — `--orient portrait --min-width 800 --license
   CC0,PD` narrows; `--diverse` folds same-scene crops (dHash, shared
   provenance, relations, tag-overlap+stem — the kept row carries
   `also`); `--exact` for person names; `--subject X` for the subject
   namespace.
4. **Decide** — `ae search … --sheet candidates.jpg` (cells: #id,
   license, dims, why), then `ae checkout <ids> --to assets/ --credits
   CREDITS.md --work <id> --role reference --purpose "slot: motif
   rose-window"` — the work part note records `used_for` + the purpose,
   and `ae works report <id> --with-assets` is the one-shot coverage
   table (id/role/note/path/license).
5. **Write the slots back** — the episode's entities become
   `subject:` tags so the next search finds them by subject. One
   jsonl, one commit (`ae tag bulk`):

```jsonl
{"refs": [49, 50, 52], "tags": ["seal"], "ns": "subject"}
{"ref": 53, "tags": ["abelard"]}
```

   (`ns` applies to BARE tags — `"seal"` + `ns:subject` stores
   `subject:seal`. A `subject:` namespace with 0 tags makes search
   say so — the namespace hint tells you to create it here.)

Episode-shaped projects: `works add <title> --kind episode`, one part
per slot role; `works report` is the coverage dashboard.

## Session journal

The journal records **what moved, when, why** — so later you can ask
"while the user was doing X, which assets did the agent extract, and
what did they contain?" without re-reading any conversation.

**It journals itself.** `ae import` / `ae fetch` record a `deposit`
event per asset (with a tag snapshot), `ae checkout` an `extract`, and
`ae get` a `read` — but only when a session is already active. The
first deposit/extract opens one implicitly (project = cwd). The
**browse layer** journals too: `ae sheet` (op=sheet, deduped on
query+filters) and `ae preview` (op=preview, every look) record what
you LOOKED at — assets are usually chosen from contact sheets, and
without this the journal's biggest positive-sample source was invisible
— and `ae scan` leaves a session-level note (op=scan, never deposit
events: resolution stays extract-only).

For the narrative, open one explicitly at the start of slot work:

```sh
ae session open --project <cwd> --purpose "the rose-window chapter" \
    [--harness pi --harness-session-id <id>]
ae session note "re-rendered plate-11.7 light; OCR'd the seal"
# … search / fetch / import / checkout as usual — events ride along …
ae session close
```

`--purpose` on import/fetch/checkout stamps the event's why at write
time (slot-level: "slot: motif rose-window"). A `relate` made mid-
session is journaled too (note/relate). Read back with
`ae session show|assets` (timeline + the assets moved),
`ae session touched <ref>` (reverse: every session that touched one
asset), `ae session find <text>` (LIKE over purposes + notes),
`ae session list --project <dir>`.

**The gaps flow.** Purpose is the field most likely missing, so absence
is a visible state: `ae session gaps` lists sessions without purpose
AND the deposit/extract events without a purpose_note — with the event
detail and its repair command per line. An event without its own
`--purpose` inherits the session's (marked `purpose_inherited`);
`annotate <uid> --purpose` backfills the session's events;
`annotate --event <id> --purpose "…"` fills one. When the user finishes
reviewing a project's assets (or gaps is non-empty), ask: *"N assets
entered during <project> <dates> — what were they for, and where did
each come from?"* then fill in via `annotate`. Purpose text is free
text (it can quote the conversation) and stays local — no export ships
it.

Integrity rules worth knowing: an explicit session ref is STRICT (`close
999` with a bogus ref errors instead of silently closing the active
session); a second `open` for a project with one open errors naming the
uid (parallel agents: `--allow-multiple` + `AE_SESSION`);
`--session <uid>` on import/checkout/fetch pins the journal target
instead of racing the newest-open fallback; a ref onto a CLOSED session
is a post-hoc append across the seal boundary — it errors unless
`--allow-closed` (note/annotate stay allowed: user intent); `session
show` hides `read` events unless `--all`; `gaps --project/--since`
filter the whole purpose-less predicate.

**The recommend event.** `ae recommend` / the MCP `recommend` tool
journal a `recommend` event when a session is open: the candidate set,
the served order (`cand_order`, seeded shuffle), R0's control vector,
the rendered prompt bytes (stored — export never re-renders). Resolution
is batch-aware and computed at read time: everything extracted/deposited
from the candidates before the next recommend or the session close is
**accepted** (a set — moments average 7.4 acceptances, not one pick);
the rest are negatives; a next recommend with no extract supersedes; a
close with none is a miss. The event contract is frozen: `scores` and
`scores_r0` are both in OPTIONS space (`scores_index`), `arm`/`coin`
record the ε-coin control draw, `p_max`/`n_options`/`chance_corrected`
the confidence context. Search events ride along too (op='search',
deduped per session, top-10 ids, user-visible filters only). The
training pool: `ae session export --for-train [--out PATH]
[--format jsonl|startlux] [--include-unresolved]` — accepted-only by
default (a superseded/miss/pending window carries an all-zero target;
the flag ships them for eval/audit), newest 20 per session.

**Verifying against a production library: use a copy.** Session/
checkout/fetch probes WRITE (events, extracted files, work parts) — a
retest run against the live db leaves test sessions in the journal
permanently (one did, for a round). `cp data/assets.db /tmp/ae_v/t.db`
+ `--db /tmp/ae_v/t.db` (or `AE_DB`) for every write probe; read-only
surfaces (search/show/list/gaps) are safe on the live db.

## Deposit triage

`ae import` places exactly the files you name — *which* files are worth
depositing is a judgment call. Three questions per candidate:

1. **Can a smaller file regenerate it?** Generator + its output → deposit
   the generator only (scripts are KBs; renders are GBs).
2. **Big low-leverage third-party dependency?** A 148 MB soundfont + the
   228 KB MIDI that generates audio from it → deposit the MIDI + its
   LICENSE/SOURCES manifest, not the soundfont. Exception: the user
   explicitly wants an offline archive of the large third-party material.
3. **Intermediate, cache, lock, or duplicate?** → drop it.

**Deposit:** generators first (scripts, storyboards, configs, scene
definitions), small original inputs code can't regenerate, provenance &
license files (SOURCES.md, LICENSE, README). **Drop:** regenerable
products (`out/`, `dist/`, final mp4/wav, previews, contact sheets),
caches & intermediates (`*.npz`, `__pycache__`, `*.bak`, `*-old*`), locks
& tool configs, big third-party assets (keep their SOURCES/LICENSE and
record the drop). Exception: when the repo *is* the library/package, its
products are the assets.

**Procedure:**

- `--dry-run` first → show the user two lines: keep N files / X KB; drop
  M / Y MB grouped by reason. Wait for confirmation.
- Import in groups, preserving structure: `--recursive --keep-tree --to
  <work>/<origdir> --role <generator|asset|source|licence|doc> --tag …`
  (flat `--recursive` collides same-name files into `-2` suffixes).
- Third-party small inputs always get `--license`/`--credit` copied from
  SOURCES.md / LICENSE. Unsure → `--tag value:review` + list separately.
- `--report <deposit.json>` + `--dropped <list.json>` (path/bytes/reason/
  license per drop) → the user reviews what was taken *and* what was left.

**Backfill external products (SLM/OCR)** — an outside tool produced
`book.pdf → ch01.md`: `ae import ch01.md --root <R> --to <reldir> --work <id>
--role original_md` (or `translation`), then `ae annotate <md-ref>
--text-file <path>` if the body needs overwriting, and hang it on the
source: `ae relate <md> <pdf> source-of`.

## Automation

No watcher — cron/launchd is enough (`scan_state` makes rescans cheap):

```sh
# crontab: rescan every root nightly
0 3 * * * cd <engine> && ./../.venv/bin/ae scan --all --json >> /tmp/ae-scan.log 2>&1
```