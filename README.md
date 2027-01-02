# asset-engine

[![CI](https://github.com/cooper-atelier/asset-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/cooper-atelier/asset-engine/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![License](https://img.shields.io/badge/license-MITNC--1.1-orange)
![Tests](https://img.shields.io/badge/tests-519-brightgreen)
![Deps](https://img.shields.io/badge/deps-Pillow%20%2B%20numpy%20%2B%20SQLite-lightgrey)

**A local, headless asset library that AI agents can actually search — and
use safely.**

Point it at any folders. Every file gets a sha256 identity (hardlinked
mirrors collapse into one asset), the engine extracts what it can
(dimensions, durations, text, near-duplicate hashes), keeps rights,
provenance and lifecycle next to the asset, and exposes one CLI plus an
MCP server so an agent can find, preview, check out and deposit material
with a credits trail. No Docker, no database server, no model weights —
Python 3.12 + SQLite + Pillow + numpy (the optional vector tier's
embedder lives in its own venv).

License: [MITNC-1.1](LICENSE) — MIT plus a No Capture clause, so an
extraction API can't be used to train a capture system over your corpus
([details](#license)).

**[English](README.md) · [中文](README.zh-CN.md)** — ad & story pages:
[EN](https://cooper-atelier.github.io/asset-engine-ad-web-en/) ·
[中文](https://cooper-atelier.github.io/asset-engine-ad-web-cn/).

```console
$ ae search --media --query "rose window" --limit 3
id  kind   category  name                                                             tags                                                      score
--  -----  --------  ---------------------------------------------------------------  --------------------------------------------------------  ------------------
32  photo  photos    03_rose-window-of-saint-roch-church-in-quebec-city-jpg.jpg       style:editorial-print,style:gothic,style:manuscript(+16)  -53.41980994979594
30  photo  photos    01_gothic-architecture-in-france-england-and-italy-1915-147.jpg  style:editorial-print,style:gothic,style:manuscript(+11)  -46.39855066386408
31  photo  photos    02_gothic-architecture-in-france-england-and-italy-1915-147.jpg  style:editorial-print,style:gothic,style:manuscript(+11)  -46.39855066386408

$ ae sheet --query gothic --kind photo --limit 16 --out /tmp/sheet.jpg
$ ae checkout 32 30 31 --to assets/historical --credits CREDITS.md
```

![Contact sheet — ae sheet --query gothic --kind photo](assets/sheet.jpg)

## Why

- **Agents can find things.** Weighted bm25 over path/tags/facets/body;
  CJK terms match mid-sentence through bigram body + description indexes
  — no corpus-scale scan (a 145M-char library answers 数学/几何/玫瑰窗
  in 0.2–0.4 s), and a natural-language question hits the docs holding
  its content words. `--expand` cross-language bridging, `--media`/
  `--hero` presets that stop book figures and render caches from burying
  real material — a bge-m3 vector tier (`--vec K`) joins cosine-top
  members the lexical indexes miss — and a hint after every search that
  tells the agent *why* the results look the way they do (media buried,
  subject missing from the corpus, stale index, a coverage gap to
  bridge, or a slow LIKE fallback the query went through).
- **Agents can use things safely.** Rights and provenance live next to
  every asset; `optimize` stages keep/demote decisions as *proposals* an
  agent applies; quarantine moves files, never deletes; `checkout` copies
  material out **with its license/credit/sha256 trail** written to a
  CREDITS file; `import` brings a project's new assets back with dedupe,
  placement and a reviewable deposit report.
- **It remembers why.** The session journal — pi-harness style —
  records what moved and why: extraction, deposit, purpose, session by
  session. `import`/`checkout`/`get` journal themselves (with a tag
  snapshot at event time); `--purpose` stamps the intent at write time;
  `session gaps` queues the ask-user completion when nobody recorded
  it. The conversation stays where the harness keeps it, and the
  journal points at it.
- **Zero infrastructure.** One Python package, two dependencies (Pillow,
  numpy), one SQLite file. The whole engine is ~14k lines (25 modules)
  you can read in an afternoon.

## Quickstart (60 seconds)

```sh
uv sync                                     # Python 3.12+, Pillow, numpy, pytest
uv run ae init --db data/assets.db
uv run ae root add corpus /path/to/your/asset-dir    # any directory
uv run ae scan --all                        # resumable; minutes at 60k files
uv run ae search --media --query your-subject --limit 5
uv run ae sheet --category photos --out sheet.jpg
uv run ae checkout <ids…> --to assets/picked --credits CREDITS.md
```

Classification ships a **starter rule kit** (topic regexes, directory
conventions, a CN/EN synonym table) — a floor, not a ceiling. Honest
note: the topic regexes, directory conventions (`fig/`, `zh/`,
`media/videos/`…) and the hero set are one example corpus's profile.
It extends without Python: a **profile.toml** (`--profile` /
`AE_PROFILE`) adds topics, directory conventions and hero kinds on top
of the built-ins, and `ae doctor` / `ae report synonyms` name the
vocabulary with 0 hits in YOUR db. The no-Python surfaces also include
`synonyms.json`, `ae tag alias add`, `ae tag parent add`, and
`formats.d/` drop-ins (see [Extending](#extending)).

## Agent integration

**MCP** (20 tools: scan / search / recommend / similar / get / tag / rate /
relate / annotate / works / import / optimize_report / optimize_apply /
stats / export_sidecars / db / doctor / fetch / session / vec):

```json
{
  "mcpServers": {
    "asset-engine": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/asset-engine", "ae", "mcp"]
    }
  }
}
```

**Skill** — the operator contract (command shapes, ref forms, query
surface, optimize + deposit workflows, pitfalls) as an agent skill:

```sh
ln -s <repo>/skill/asset-engine ~/.agents/skills/asset-engine
```

Three workflows it standardizes:

```sh
# fetch — the agent needs material for a project
ae search --media --query subject --limit 10   →  ae sheet  →  ae checkout --credits

# deposit — after the user reviews what the project produced
ae import out/*.png out/*.mp4 --root corpus --work <id> \
    --dry-run            # plan: what would land where, what dedupes
ae import out/ ... --to <work>/<origdir> --keep-tree --report deposit.json

# journal — the session records what moved and why, automatically
ae session open --project <cwd> --purpose "the rose-window chapter"
ae import out/ ... --purpose "slot: motif rose-window"
ae session close         # or let the next deposit open the next session
```

## What it does

| Problem | Answer |
|---|---|
| "Do I already have this?" | sha256 identity; hardlinked mirrors collapse to one asset with N locations; `report duplicates --near` (dHash, report-only) |
| Search drowns in docs; CJK recall is 10–30% | Weighted bm25 + bigram body/description indexes + `--any` + `--media`/`--hero` prior + zero-media hints |
| "Is this usable?" | Rights (license/credit/publishable), provenance (source root, adopter, timestamps), lifecycle (active/superseded/generated/quarantined) |
| Bulk exports pollute the library | `optimize report` proposes keep/demote per rule; apply stages them; quarantine moves, never deletes; `--curated` filters to tagged/described/rated |
| Browsing without a UI | `facets` (vocabulary + counts), `sheet` (contact sheets with #id + license per cell), `preview` (one asset, everything) |
| Taking material out | `checkout <refs> --to DIR --credits CREDITS.md` — copy/hardlink out with the rights trail |
| Bringing material back | `import` — dedupe, placement, tags/work/rights, dry-run plan, `--keep-tree`, deposit report, `--dropped` list |
| "What moved, when, why?" | the `session` journal — import/checkout/get record deposit/extract/read events automatically (tag snapshot at event time); `session touched <ref>` reverses, `gaps` queues the ask-user purpose completion |
| "Which material serves this task?" | `recommend` — the ladder: engine recall (optionally `--vec K`, the bge-m3 quota union) → R0 rules → house render (25 + none) → letter readout when the routed SLM is in play; journaled with the candidate set, resolved batch-aware at checkout; `ae session export --for-train` builds the training pool |
| The corpus lacks the subject | `fetch --query` — Commons search → cache + backoff → import with per-file rights + provenance; zero-row hints name the gap |
| Which db am I in? | `doctor` — db identity + resolution source, roots, curated coverage, FTS drift, config contents, shim status; every `--json` payload carries `db_path` |
| The agent needs a contract | 20 MCP tools + one CLI + a bundled skill; CLI↔MCP parity is tested |
| Formats keep growing | One format registry drives every ext-set; `formats.d/` drop-ins add formats without touching the core |
| Descriptions written elsewhere | `export-okf` / `adopt-okf` — a description-layer mirror (one `.md` per asset + navigation index); the DB stays truth |

## Compared with

| | local-first | headless / agent | CJK + full-text | contact sheets | rights & provenance | deps |
|---|---|---|---|---|---|---|
| **asset-engine** | ✅ | ✅ (CLI + MCP + skill) | ✅ (bigram body + desc indexes) | ✅ | ✅ (license/credit/lifecycle/credits trail) | Pillow + SQLite |
| Hydrus | ✅ | ✅ (HTTP API) | partial | ✅ | partial (tags, not rights) | heavy client |
| TagStudio | ✅ | partial | ✅ | partial | partial | Electron/UI |
| TagSpaces | ✅ | partial (sidecars) | ✅ | partial | partial | Electron/UI |
| Immich / PhotoPrism | ✅ | partial | partial | ✅ (UI) | partial (faces/EXIF) | Docker + services |
| czkawka | ✅ | partial | — | — | — | GUI/CLI tool |
| DVC | ✅ | ✅ | — | — | ✅ (git-tracked) | git + remote |

Honest gaps: the vector tier is **brute-force cosine** (no ANN index —
not needed at 38k, where it is milliseconds) over path+tags+description
text (an image encoder is the next ceiling), **no thumbnail server or
browser UI**, single-user, and the LIKE fallback grows linearly with
corpus size. For a human-facing photo browser, Immich/PhotoPrism win;
for an agent's working memory with a credits trail, this is the shape.

## Boundaries — what it doesn't do

- **Semantic search is the vec tier, not the engine.** `--vec K` recalls
  by bge-m3 cosine over root-relative path + tags + description (the
  index is portable and generation-stamped; the weights are local-only).
  Its ceiling is the embedded text — the description backfill recipe is
  in the skill: an agent writes descriptions (`ae annotate <ref>
  --text-file desc.md` or a manifest/OKF adoption), they land in the
  description index, and both the lexical and vector tiers reach them.
- **No UI.** `sheet` renders contact sheets to a file; `preview` dumps
  one asset's full bundle.
- **No daemon.** Watcher-shaped workflows are a cron recipe in the skill
  (`scan --all` is a 2-second no-op when nothing changed).
- **No deletes.** Optimize quarantines (moves); `root remove` unlinks
  locations; assets go `missing`, never vanish.

## Extending

- **Formats** — `asset_engine/formats.py`: one line per extension
  (kind/category/subtype/extractor); every ext-set in the engine derives
  from it. `formats.d/` (or `$AE_FORMATS_D`) drops in new formats without
  touching the core; broken drop-ins are isolated at load.
- **Vocabulary** — `~/.config/asset-engine/synonyms.json` (extends the
  built-in CN/EN starter), `ae tag alias add`, `ae tag parent add`.
- **Descriptions** — OKF bundles (`export-okf`/`adopt-okf`, `--overwrite`
  for re-sync) or per-asset `annotate --text-file`.
- **Topic rules** — a **profile.toml** (`--profile` / `AE_PROFILE`:
  `[topics]`/`[dirs]`/`[hero]`, extending the shipped default in
  `asset_engine/rules.py`; schema errors carry file + line). No profile
  file = the built-ins, corpus-shaped but editable.

## Status

v0.1.0 + the recommendation ladder + the v2 recall infrastructure. 519
tests (fixture-corpus golden ranking set, write→read-back matrix,
format-registry guards, invariant sequences, CLI↔MCP parity, format +
protocol fuzz, the ladder suite, the vector-recall suite).
Built and re-reviewed over twenty-plus adversarial rounds; the QA
ledger is kept outside the public repo, and the corpus-driven benchmark
— retrieval metrics over public corpora, the five-mode CJK latency
bench, task metrics, the ladder's journal-native backtest, the recorded
scores — lives in its own repo:
[asset-engine-benchmark](https://github.com/cooper-atelier/asset-engine-benchmark).
Known limits: single-char and `--substring` CJK terms still ride the
LIKE tier (the body bigram index covers ≥2-char runs), and the hero
prior wants curated signals to shine.

### Where the ladder stands (2027-01)

The ladder ships at **v0** — the first rung with a model: engine recall
→ R0 rules (always the control arm) → a 25+none house render → a single
letter out of the routed local SLM (a decision model with a letter
readout), every call journaled with the frozen candidate set. The session journal already records what moved
and why (searches, sheets, recommendations, checkouts, deposits, stated
purposes), and `ae session export --for-train` builds the training pool.
The **v2 recall infrastructure** ships beside it: `asset_vecs` (schema
v6; v7 stamps every vector with its text-formula version, weights
identity and max_len, so a changed formula under one label is detected
instead of mixed silently), bge-m3 1024-dim embeddings (`ae vec build`,
incremental, local-only weights), a `--vec K` quota union on
search/sheet/recommend, and the MCP `vec` tool. The CLI's one-shot
`--vec` pays the model load on every call (~4 s on this machine);
batch evaluation rides a long-lived process, and `stats.vec.embed_ms`
is the per-query cost once loaded.

The coverage probe — the gate that decides when v1's LoRA earns its
data — reads **5.4%** of the journal's taken assets in the top-25 recall
of their own stated purposes; the vec tier lifts it to **16.4%** (k=10)
and **21.8%** (k=25) — 14 moments, test-excluded, on the reproducible
root-relative index. The query side ran its own A/B: the model's retrieval
instruction reads ~1.5× WORSE than the bare query on catalog-style docs
(10.9% vs 16.4% at k=10 — the instruction is tuned for passage retrieval;
these docs are short path+tags+desc lines), so `AE_VEC_QUERY_PREFIX`
defaults EMPTY. The ≥50% gate still binds, so recall remains the live
experiment (the k-dial, description backfill, synonyms): a reranker cannot
fix recall, and the embedder is what feeds it.

What is *not* built yet, on purpose:

- **v1 — journal LoRA.** No training data exists until the journal accrues
  ~200 resolved moments (currently 3 recommend sessions; the observed
  rate is ~2.5 moments/day, so ~8–10 weeks). The gate is the coverage
  probe, not the clock.
- **Semantic generation.** bge-m3 now generates candidates (cosine over
  the whole library, `ae vec search` is the pure form); the SLM's
  preference readout still only reranks them. The lexical side carries
  bm25, CJK bigram indexes, LIKE, dHash near-dupes, and the journal's
  tag/profile affinity.

Two boundaries worth knowing: the ladder's **model path** (when the
routed SLM is in play) rides **CC BY-NC 4.0 weights** — R0 (rules) is
the license-clean path, `ae model` shows which is in play; and **prompt content is corpus text** — candidate rows carry
paths/tags/descriptions/bodies into the render, sanitized (control
chars, state-block lookalikes) but not trusted.

## Install

```sh
git clone https://github.com/cooper-atelier/asset-engine
cd asset-engine && uv sync
```

Optional global `ae`: `uv tool install -e .`, or use `bin/ae` — the shim
keeps your cwd (relative `--to`/`--credits`/`--db` land where you run
it) and defaults `AE_DB` to the checkout's `data/assets.db` so it works
from any directory; when the command might write to the DB it prints a
one-line reminder on stderr, so a stray `import` can't silently land in
the checkout. The DB resolves `--db` > `AE_DB` >
`~/.config/asset-engine/config` (`db = <path>`, absolute) > the nearest
parent repo root; only `ae init` creates one (a random directory errors
instead of silently building an empty DB), and it persists the chosen
path to the config file.

Tests: `uv run pytest tests/ -q` — seconds, no network, no real DB
required (the golden ranking set builds its own fixture corpus).

Contributor guide (schema, scan invariants, module map, rejected
designs): [AGENTS.md](AGENTS.md). Agent contract:
[skill/asset-engine/](skill/asset-engine/SKILL.md).

## License

[MITNC-1.1](LICENSE) — MIT plus a No Capture clause. Source-available,
**not OSI-approved**: use, modify and redistribute freely, with
text-and-data-mining rights reserved against Excluded Parties (Section 2
of the license text) — the clause exists so a future training-capture
system can't swallow a corpus through this engine's own extraction API.
SPDX: `LicenseRef-MITNC-1.1`.