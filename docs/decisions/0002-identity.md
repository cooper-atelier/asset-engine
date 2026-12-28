# 0002 — Identity: sha256 primary, paths as locations

**Introduced:** round 1 (the original plan, Hydrus-derived).

**Problem.** The corpora hardlink the same bytes across library/archive/source trees (11,850 pairs) and re-save near-identical files. Path identity (TagStudio-style) would treat every copy as a separate asset; hash identity needs a rule for which path a search result shows.

**Choice.** sha256 is the primary identity; every path is a `locations` row (N per asset); one asset exposes its **primary** path in results. Hardlink pairs collapse to one asset automatically.

**Cost.** A search hit on a non-primary location still shows the primary path — an eval harness mapping docids back must resolve *all* locations, not just the primary (this bit the first benchmark run).

**Alternative.** Path identity + relink heuristics — rejected: weaker (mtime/size relink is guesswork) and the corpora demonstrably share bytes by inode.