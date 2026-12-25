## asset-engine

Headless local **data-asset management engine** for agents. No UI: one core
Python library + the `ae` CLI + a hand-rolled MCP stdio server.

Roots are **any directories you register** (`ae root add <name> <path>`) —
the engine imposes no corpus layout; classification ships a starter rule kit
you edit to fit your corpus.

Built for the two agent directions: **fetch** (search/get/path — find the
right asset, check rights/lifecycle, copy from its primary location) and
**deposit** (`works add` a project, `import` its new assets with dedupe,
placement, metadata and a reviewable deposit report).

- **Identity** — sha256; hardlinked mirrors across roots collapse to one
  asset with N locations.
- **Ingest** — root walk with a resumable `scan_state` cache, gitignore-style
  `.aeignore`, zero-byte + dangling-symlink guards.
- **Extract** — Pillow dims, MP4/M4A duration via stdlib box walk, MP3 frame
  walk, WAV RIFF parse, code + text bodies → `texts.body` → FTS5 (with
  camelCase/snake_case identifier splits for code).
- **Classify** — book-dir conventions (figures / animations / renders /
  translations / source-books / code) + a starter TOPIC_RULES kit.
- **Adopt** — a `manifest.jsonl` (facets, rights, tags, provenance) and
  list-scan snapshots (works model + conventional part roles).
- **Relations** — `generated-by`, `translation-of`, `version-of`, `part-of`,
  OCR hints; manual relations win over rule-inferred ones.
- **Search** — facets + tags (AND/NOT, namespaces) + FTS5 with per-term AND
  groups: **CJK terms match FTS-prefix OR path/body LIKE** (mid-sentence
  recall — unicode61 tokens CJK runs whole), `--expand` bridges languages
  via tag aliases + an editable synonym table, `--media` presets
  visual/audio kinds with a hero ×2 prior (book figures stop burying
  real material), weighted bm25 + a description-layer bigram index keep
  photos from drowning in doc bodies, and hints cover every zero-media
  shape (buried / none / stale index / missing coverage).
- **Optimize** — rule-proposed keep/demote decisions (renders demoted,
  generators protected, version chains superseded, OCR noise flagged, missing
  sources reported) staged as proposals an agent applies; optional quarantine
  (moves, never deletes).
- **Sidecars** — `ae export-sidecars` writes `.ae/<relpath>.json` mirrors
  (TagSpaces-style allowlist); `ae import-sidecars` folds externally edited
  mirrors back (tags/rating/rights).
- **Interop** — `ae export --format csv|jsonl|bibtex` read-only snapshots.
- **Near-duplicates** — `ae report duplicates --near` (Pillow dHash;
  identical hashes fold into exact groups, bounded heap, report-only
  candidates, never decisions).
- **Format registry** — `asset_engine/formats.py`: one line per format,
  every ext-set derives from it; native extractors (dims, durations, SMF
  text events, SVG dims, ipynb cells) + `formats.d/` drop-ins.
- **Tag tree** — `ae tag alias …` / `ae tag parent …` management entries.
- **Discovery** — `ae facets` (browse the vocabulary before you query),
  `ae sheet` (Pillow contact sheets, `#id + license` per cell), `ae preview`.
- **Checkout** — `ae checkout <refs…> --to DIR --credits CREDITS.md`: the
  reverse of import — copies out with the rights trail + work part.
- **OKF** — `ae export-okf` / `adopt-okf`: description-layer mirror (one
  `.md` per asset + an `index.md` navigation page); the DB stays truth.

## Install

```sh
uv sync            # Python 3.12 venv (.python-version pins it), Pillow, pytest
```

Optional global `ae`: `uv tool install -e .` (or a `~/bin` wrapper). The DB
is resolved `--db` > `AE_DB` > `~/.config/asset-engine/config` (`db = <path>`)
> the nearest parent repo root; **only `ae init` creates one** — running
from a random directory errors instead of silently building an empty
`./data/assets.db`. `--json` shapes: `search` returns
`{"rows": [...], "hints": [...]}` (the MCP `search` tool returns the bare
list); most other commands return their result object directly.

## Quickstart

```sh
uv run ae init --db data/assets.db
uv run ae root add corpus /path/to/your/asset-dir     # any directory
uv run ae scan --all                                   # resumable, minutes-scale
uv run ae adopt-manifest corpus/manifest.jsonl         # optional adoption rows
uv run ae infer-relations
uv run ae search --query ellipse --category figures --limit 5
uv run ae get "<primary path from the results>"        # any ref form
uv run ae optimize report                               # → proposals
uv run ae optimize apply <run-id> --rule render-generated --yes
uv run ae stats
```

Agent contract (commands, ref forms, query surface, optimize workflow,
sidecar format, pitfalls): the bundled **skill** —
[`skill/asset-engine/`](skill/asset-engine/SKILL.md). Install it for
cross-directory agent use:

```sh
ln -s <repo>/skill/asset-engine ~/.agents/skills/asset-engine
```

Contributor guide (schema, scan invariants, module map):
**[AGENTS.md](AGENTS.md)**.

## Agent workflow

```sh
# fetch: find assets for a project
uv run ae search --query ellipse --category figures --limit 10
uv run ae get "<path>" --json              # rights/lifecycle/locations
uv run ae path "<path>"                    # just the primary path
uv run ae works add "my-project" --kind project
uv run ae works part add <work-id> <ref> --role reference   # what it used

# deposit: after the user reviews the project's asset report
uv run ae import out/fig_*.png out/render.mp4 --root corpus \
    --work <work-id> --topic geometry --tag myproject \
    --report deposit-report.json
# sha256 dedupe (already-present -> reported, and deposit metadata still
# applies), hardlink into <root>/imports/<work-slug> (or --to), scan-ingest,
# tags/work/rights, report. Use --link copy for artifacts you will edit —
# the default hardlink shares the inode with the source.
```

## Tests

```sh
uv run pytest tests/ -q        # 157 tests, seconds
```

Fixture corpus: a generic book tree (source ebook, chapter md + translation,
fig PNGs, manim render mp4, scripts, hardlink pair, version pair) —
scan/classify/adopt/relations/search/optimize/MCP/import covered, plus
committed real audio fixtures (vorbis-in-Ogg + FLAC + Opus) and regression
suites keyed to ten review rounds (P0-1…P2-20, N1–N11, R3-1…R3-4,
R4-1…R4-3, R5-1…R5-5, R6-1…R6-7, R7-1, R8-1…R8-2, D-1…D-5, R9/R10/R11/
R12/R13), a CJK recall golden set, format-registry
guards, a write→read-back matrix, a seeded 150-step invariant sequence
(edit/delete/restore/rollback/import/root-relink), a mixed-ops invariant
gauntlet, a CLI↔MCP parity test, and query/ref fuzz.

## MCP

`uv run ae mcp` — newline-delimited JSON-RPC 2.0 stdio, 14 tools
(scan/search/get/tag/rate/relate/annotate/works/import/optimize_report/
optimize_apply/stats/export_sidecars/db). Client registration in AGENTS.md.

## License

[MITNC-1.1](LICENSE) — MIT + No Capture. Source-available (not OSI): use,
modify, and redistribute freely, with text-and-data-mining rights reserved
against Excluded Parties (Section 2 of the license text). SPDX:
`LicenseRef-MITNC-1.1`.

## Design provenance

Contracts extracted during development from: Hydrus (sha256 identity,
namespaced tags, headless API split), TagStudio (folder-library
sync/reconcile), Omeka-S (EAV store), TagSpaces (`.ts/` sidecars), and the
author's own curation pipeline (the rules kit, manifest + list-scan
adoption).