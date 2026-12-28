# 0008 — The optimize layer: rule-proposed, agent-decided

**Introduced:** round 1 (the load-bearing extra requirement).

**Problem.** Work corpora accumulate renders, OCR-ish figures, and multi-version texts. Auto-demoting is dangerous (a "superseded" draft may be the one the user cites); auto-keeping buries the signal.

**Choice.** Rules propose, the agent decides: `optimize report` evaluates predicates (render-generated/orphan, version-supersede, ocr-noise, generator-keep, unlocated-source) into `optimize_proposals` (state=proposed), and `optimize apply` executes what a run's decided_by says. Lifecycle (`active/superseded/generated/quarantined`) and ratings carry the decision; quarantine is an explicit `--quarantine-dir` move, never a delete. Quarantine proposals are emitted by the report so they're visible before apply.

**Cost.** A proposal backlog (thousands of rows) that only pays off if an agent reviews it — the report is the interface.

**Alternative.** Auto-apply — rejected: source-priority (manual > rule) exists precisely because rule verdicts are guesses; auto-applying them would make manual overrides racy.