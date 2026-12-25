# Security policy

## Scope

asset-engine is a **local, single-user tool**: no network client, no
daemon, no server. The surfaces are the CLI, the SQLite file, and the
MCP stdio server (spawned by the agent client, newline-delimited JSON-RPC
2.0 on stdio — no socket, no auth by design). File permissions on the
checkout, the DB, and the registered roots are the access boundary.

## What that implies

- **The engine never fetches.** External material enters through `ae
  import` (the agent downloads with its own tools) or the skill's fetch
  recipe. A scanned file's path, name, bytes, and extracted text land in
  the DB, the FTS index, sidecars, exports, and OKF bundles — treat
  filenames and descriptions in an untrusted corpus as *content*, not
  instructions.
- **`formats.d/` drop-ins are code.** A drop-in module is imported and
  its extractor called. Only load drop-ins you wrote (directory:
  `asset_engine/formats.d/` or `$AE_FORMATS_D`); a broken drop-in is
  isolated at load, but a *malicious* one runs with your privileges.
- **`import-sidecars` / `adopt-okf` / `adopt-manifest` read files from
  disk** and fold them into tags/rating/rights/texts. The parsers are
  hand-rolled and defensive (corrupt JSON skipped, block scalars parsed,
  frontmatter quoted/unquoted), but a hostile bundle is trusted input by
  design — adopt bundles you produced or reviewed.
- **The DB and exports carry absolute paths.** Rights trails, CREDITS
  files, sidecars, and CSV/JSONL/BibTeX exports expose directory layout.
  Sanitize before publishing a corpus (this repo's own ledgers are the
  example: `REVIEW.md` documents the pre-release path scrub).
- **No deletes, by design.** Optimize quarantines (moves), `root remove`
  detaches locations, assets go `missing`. Destructive operations are
  the user's `mv`/`rm`, outside the engine.

## Reporting

GitHub issues (or a private report to the maintainer via the repository
host) for:

- an untrusted-corpus file that escapes its parse (a drop-in or extractor
  that runs/writes beyond its contract, a sidecar/OKF/manifest that
  injects beyond tags/rating/rights/text),
- MCP/CLI surfaces that write outside the DB and the explicit `--to`/
  `--out`/`--credits` destinations (e.g. an apply that deletes instead
  of quarantining),
- index or rights inconsistencies that survive `ae db check-fts`.

There is no bug bounty and no supported version before 0.1.0.