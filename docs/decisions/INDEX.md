# Decision index

The engine evolved over ~23 review rounds against a private QA ledger
(`docs/reviews/`, not shipped). This index maps those rounds to the public
decision records in this directory — every round number is traceable to what
it decided.

| Rounds | Decision | Doc |
|---|---|---|
| 23 | Scope: asset library for agents + the body index; honest CJK wording | [0001](0001-scope.md) |
| 1 | sha256 identity, paths as locations, primary-path exposure | [0002](0002-identity.md) |
| 12–13, 23 | CJK retrieval: probe→LIKE, desc/body bigram indexes, batched scoring | [0003](0003-cjk-retrieval.md) |
| 8, 23 | License: LicenseRef-MITNC-1.1 kept deliberately | [0004](0004-license.md) |
| 19–22 | Session journal: engine-native events, gaps as the ask-user queue | [0005](0005-session-journal.md) |
| 9, 23 | MCP surface: hand-rolled stdio, action tools, service layer | [0006](0006-mcp-surface.md) |
| 10–13, 21–22 | Search ranking: per-term groups, column weights, hint taxonomy | [0007](0007-search-ranking.md) |
| 1 | Optimize layer: rule-proposed, agent-decided | [0008](0008-optimize.md) |
| 1, 10 | Sidecars: export mirror + read-back import | [0009](0009-sidecars.md) |
| 23 | Benchmark strategy: L1–L4 layers | [0010](0010-benchmark.md) |

Rounds 2–7 built the engine itself (scaffold, references, schema, scan/adopt,
relations, search, CLI/MCP/sidecars) under the decisions above; rounds 14–18
were search-quality and deposit-triage refinements that landed inside
[0007](0007-search-ranking.md) and [0009](0009-sidecars.md); round 22's
gaps/diverse/seal fixes are recorded in
[0005](0005-session-journal.md) and [0007](0007-search-ranking.md).

Format per doc: problem / choice / cost / alternative, with the round that
introduced it.