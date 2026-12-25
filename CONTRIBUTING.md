# Contributing

Dev setup and the lay of the land live in [AGENTS.md](AGENTS.md) (schema,
scan invariants, module map, rejected designs). The short version:

```sh
git clone https://github.com/cooper-atelier/asset-engine
cd asset-engine
uv sync                      # Python 3.12+, Pillow, pytest
uv run pytest tests/ -q      # 159 tests, seconds, no network, no real DB
uv build                     # wheel (module) + sdist (module + tests/skill/bin)
```

## Ground rules

- **One source of truth per fact.** Extension sets derive from the format
  registry (`asset_engine/formats.py`); filter/WHERE assembly is shared
  between `search()`, `media_hits()`, and `search_response()`; tag norms
  go through `model.split_tag`/`norm_tag`. If you find a second copy of a
  literal, fold it.
- **CLI ↔ MCP parity.** Every mutating capability exists on both surfaces
  (or is documented as CLI-only). `test_cli_mcp_parity` walks the argparse
  tree per tool; the dead-name guard (`test_dead_names.py`) flags module-
  level names with zero references.
- **Write sites that change tags COMMIT after `refresh_fts`.** The FTS
  refresh is not auto-committed; a missing commit silently rolls the
  index back at close (this was a real P1 — the guard test reopens the
  DB).
- **Ranking changes get the golden set first.** `tests/test_ranking.py`
  builds its own fixture corpus and pins recall/MRR/hero/coverage — run
  it before and after any ranking/prior/hint change.
- **New extractors are pure.** `extractor(abspath) -> dict`; DB writes
  happen only in `extract_asset`. Drop-ins (`formats.d/`) follow the same
  contract; a broken drop-in is isolated at load, never fatal.
- **Never delete user data from a rule.** Optimize quarantines (moves);
  `root remove` unlinks locations; assets go `missing`.

## Layout

```text
asset_engine/     the library (formats, scan, extract, classify, db,
                  search, near, sheet, relations, optimize, adopt,
                  importer, sidecars, okf, exporting, rules, cli, mcp)
skill/            the agent skill (SKILL.md + references/)
tests/            fixture corpus + regression suites + golden ranking
bin/ae            the cross-directory shim
docs/reviews/     the review ledger archive (rounds 1-9)
REVIEW.md         scoring + standing appendices (the QA ledger)
```

## Conventions

- Python 3.12+, stdlib + Pillow only — no new dependency without a
  measured need (the whole design budget is "readable in an afternoon").
- Errors: `error: …` on stderr + exit 2 for CLI surfaces; JSON-RPC
  errors for MCP. No tracebacks escape `main()`.
- Tests are deterministic and full-suite-safe (seeded, isolated tmp
  paths); a test that pins a mutable contract gets updated, not relaxed.
- `--json` shapes are contracts: document them in
  `skill/asset-engine/references/contract.md` when they change.