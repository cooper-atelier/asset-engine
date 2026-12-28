# 0006 — MCP surface: hand-rolled stdio, action tools, no cli imports

**Introduced:** round 9 (the server); round 23 (layering + shape rules).

**Problem.** 18 tools and ~79 CLI subcommands raise the question of whether the surface is too big, and `mcp.py` reached into `cli._IDENTITY`/`cli._doctor_payload` — protocol code importing CLI privates.

**Choice.** Keep the hand-rolled stdio JSON-RPC server (stdlib only) and the **action-tool** pattern (`db`/`works`/`tag`/`session` take an `action`). Rare search params move into a `filters` JSON object with 14 top-level params; `--help` groups into Browse/Edit/Move/Admin. `mcp.py` becomes protocol-only: payload builders live in `service.py`, enforced by an AST layering test. CLI↔MCP parity stays guarded by the parity map + schema test.

**Status:** shipped — 14 top-level search params + `filters` (unknown keys error); `service.py` carries identity/doctor/search payloads; the help epilog groups the 35 commands. Acceptance is the agent A/B in `eval/README.md` (first-call correctness / round trips / 0-row misjudgments), not tool counts.

**Cost.** Two surfaces to keep in sync (the parity test is the tax); `filters` is one level of indirection for agents.

**Alternatives.** Collapse to ≤6-7 tools — rejected: the action pattern already exists, merging just moves params into an enum, and the eight feedback rounds asked for *more* filter surface, not less. The MCP SDK — rejected: a dependency for 200 lines of JSON-RPC.