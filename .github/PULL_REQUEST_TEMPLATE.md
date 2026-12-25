## What

<!-- One paragraph: the behavior change, in user terms. -->

## Why

<!-- The workflow or review finding that motivates it. -->

## Checklist

- [ ] `uv run pytest tests/ -q` green (new behavior has a test —
      consumer-visible bugs, not wiring)
- [ ] CLI↔MCP parity: a new/changed command exists on both surfaces, or
      the divergence is deliberate and noted (`PARITY_MAP` /
      `test_cli_mcp_parity`)
- [ ] Docs touched where behavior changed (README / AGENTS.md /
      `skill/asset-engine/references/`)
- [ ] No private paths, corpus names, or user data in tracked files
      (`grep -rn "/Users/" --include="*.py" --include="*.md" .`)
- [ ] `uv build` still produces wheel + sdist with the expected includes