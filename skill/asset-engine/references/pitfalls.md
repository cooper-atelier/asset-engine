# Pitfalls

Distilled from four review rounds. Each one was a real bug or trap; the fix
is in the engine, the trap is in the assumptions.

1. **Hardlink import shares inodes.** `ae import` defaults to `hardlink`:
   the corpus copy IS your source file. Edit it in place → the corpus copy
   changes → next rescan supersedes it. Artifacts you will edit:
   `--link copy`. (Cross-device sources fall back to copy automatically.)

2. **`missing` has two faces.** `status='missing' ∧ lifecycle='superseded'`
   = edited in place (a newer asset owns the path; `db gc` collects it after
   `--days`). `status='missing'` without that lifecycle = file truly gone.
   `report missing` splits them (`superseded` vs `truly_missing`).

3. **`superseded` lifecycle has two authors.** An in-place edit sets it
   together with `status='missing'` (auto-demote — rolls back to `active`
   when the file regains the path). `optimize apply --rule version-supersede`
   sets it with `status='ok'` (a verdict — survives every rescan, including
   `--rehash`; never gc-collected). Don't "fix" one into the other.

4. **Default search hides ghosts.** Assets that lost their last location
   (edited in place) have `path=''` — excluded unless `--status missing`.
   A zero-result search on a file you know exists: check `--status missing`.

5. **`db gc`: dry-run first, and `--days 0` means same-second too.** The
   cutoff compares `last_seen` in `now_iso()` format with `<=`. The live-
   location guard means a skewed flag can't delete a live asset. Output
   shape is identical in both modes (`rows` = per-table pre-check counts).

6. **`import --to` is root-contained.** `..` or an absolute path outside the
   root → `error: --to escapes the root`. The destination is also checked
   against the root's `.aeignore` (a deposit into a scanner-skipped dir is
   half-tracked) — `--force` overrides.

7. **`.aeignore` rules apply to files too**, and the ignore files themselves
   (`.aeignore`, `.gitignore`) are never ingested as assets.

8. **MCP drops nothing silently.** Unknown `arguments` keys → `isError`
   (a typo'd `dry_rn` used to degrade `export_sidecars` into a real write).
   If a tool call errors with "unknown argument(s)", check the schema —
   CLI↔MCP parity is guarded by a test.

9. **Tags normalize hard.** NFC + lowercase + spaces→underscores at every
   write; `café` in NFD and NFC are one tag. Bare `gothic` matches any
   namespace; `--tag-ns style` constrains bare tags. Aliases resolve on
   lookup (`tag alias add geo geometry`).

10. **Relation types are closed.** `generated-by`, `version-of`,
    `translation-of`, `part-of`, `duplicate-of`, `variant-of`, `source-of`.
    A typo'd manual type would be invisible to every rule forever —
    `--force` is the escape hatch, not the default.

11. **Quarantine moves every location.** Hardlink twins included — the
    quarantine copy and the original path both move (nothing is deleted;
    location path + `note='quarantined'` update). Without `--quarantine-dir`
    quarantine proposals just stay `proposed`.

12. **`version-of` direction: src newer → dst older.** The chain rule groups
    text-ish roles by directory+stem; the non-latest member gets
    `superseded`. Figure↔script pairs don't chain (role-restricted).

13. **Sidecars are mirrors, not storage.** Hand-editing `.ae/*.json` changes
    nothing until `ae import-sidecars` folds it back (tags/rating/rights
    only). The DB is the source of truth; export overwrites on re-run.

14. **Zero-byte files are skipped by scan** (harvest precedent) — a truncated
    download never enters the corpus; it shows up on the next rescan once it
    has bytes. Dangling symlinks count as `unreadable`, not errors.

15. **Near-duplicates are candidates, never verdicts.** `report duplicates
    --near` uses dHash (flat-colour images degenerate to identical hashes —
    expect pairs among solid-color PNGs). Act on pairs via `relate
    duplicate-of` / `tag` after review; nothing auto-tags.