# 0004 — License: LicenseRef-MITNC-1.1, recorded deliberately

**Introduced:** round 8 (the swap); recorded as an explicit decision round 23.

**Problem.** The engine is built for agents, but the No-Capture clause of MITNC-1.1 excludes AI companies from using it without a commercial license — a tension between the audience and the clause. GitHub renders a `LicenseRef-*` SPDX as `NOASSERTION`.

**Choice.** Keep `LicenseRef-MITNC-1.1` (MIT + No-Capture). PEP 639 permits publishing a `LicenseRef` to PyPI; the "OSI-approved" requirement is a value judgment, not a defect. GitHub's license detection is content-based, so a custom `LicenseRef` renders as "Other"/`NOASSERTION` — intrinsic to the choice, not a missing file.

**Cost.** "Other" on GitHub's license marker; a non-OSI license deters some adopters.

**Alternative.** Plain MIT/Apache-2.0 — rejected for now: the No-Capture clause is the author's strategic choice about who benefits from agent-built libraries; reversible later without a code change.