# Session journal — recording asset extraction/deposit against user purpose

Design notes for a pi-harness-shaped record in asset-engine: *when the user was
doing X, which assets did the agent extract, what do they contain, and when the
user finished X, which assets were added — and why.*

Status: **shipped** — P0 `1d5537c`, P1/P2 the round after (schema v4),
hardened by the agent-feedback round: strict explicit refs (§4's
"explicit ref" is now real — `close 999` errors instead of closing the
active session), the duplicate-project open guard + `--session` on
import/checkout/fetch (§4's explicit-arg claim), `gaps` with the event
detail + `annotate --event` repair + purpose inheritance (§6's
"counts and date ranges" resolved as counts + event detail; hook
events are `source='agent'` — only note/annotate are `user`), `show`
hides reads unless `--all`. §9 P2 resolved as: `find` = LIKE over
purposes/notes (no FTS); a mid-session relate stamps
`relations.source='session'` (SOURCE_RANK scan 0 < manifest 1 < rule 2
< manual 3 < session 4) *and* journals a `note/relate` event carrying
the session identity the bare flag would lose; privacy noted in
contract.md (no export ships journal text yet). Ingestion B
(harness-log archaeology) dropped per review — only the live A path
exists. Everything below is grounded in observed code:
pi's session format (`~/.pi/agent/sessions/`, v3) and the engine's
existing schema (v3, 29 tables) as of `8debf87`.

---

## 1. The problem

Asset operations happen *inside* the user's work sessions with a coding agent
(pi, omp, Claude Code, or a bare CLI). Today the engine records the **asset
side** of every operation but not the **purpose side**:

- `provenance` says where an asset *came from* (path/URL), never why it moved.
- `work_parts` says an asset belongs to a work, never what the user was doing.
- `checkout --work` writes a `used_for <ts> -> <dir>` note — a hint, not a
  queryable timeline.
- A deposit that happened during some project session is indistinguishable from
  one that happened during a maintenance sweep.

The questions that should be answerable after the fact:

1. While the user was doing **X**, which assets did the agent extract?
2. What do those assets contain (tags, dimensions, descriptions, rights)?
3. When the user finished **X**, which assets were added to the library?
4. If nobody recorded what X was — ask the user.

## 2. What pi's harness actually does (observed)

`~/.pi/agent/sessions/<cwd-encoded>/<ISO-timestamp>_<ulid>.jsonl` — one
append-only JSONL per session, bucketed by project directory:

```
{"type":"session", "version":3, "id":"01a2a92a-…", "timestamp":…,"cwd":"…"}
{"type":"message", "id":"b2418ab0", "parentId":"…",
 "message":{"role":"system"|"user"|"assistant"|"toolResult",
            "content":[…blocks…], "timestamp":…}}
{"type":"custom_message", "customType":"subagent-notify", "content":…,
 "details":{…}, "display":false, …}
```

- Tree shape via `id`/`parentId` (resume/fork/compaction branches).
- `toolResult` entries carry `toolName`, `toolCallId`, `isError`, `durationMs`.
- Sidecar dirs per session hold subagent artifacts.
- The harness owns the loop: user message → assistant tool calls → results →
  assistant text, until the turn completes.

### What to borrow, what not to

| pi trait | Borrow? | Why |
|---|---|---|
| Append-only typed event journal | **yes** | This is the core shape: immutable entries, replayable timeline |
| Per-project bucketing (cwd) | **yes** | Sessions key off the working directory; the engine should too |
| Pointer to the harness store | **yes** | The conversation already exists elsewhere; reference it, don't copy it |
| `session` header entry (id/timestamp/cwd) | **yes** | One row per session with uid, cwd, harness, opened/closed |
| Tree via parentId | no | Provenance doesn't branch; the journal is a flat timeline |
| JSONL on disk | no | The DB *is* the store; pi's JSONLs are read-only inputs |
| FTS over the log | no (for now) | Journals are hundreds of rows/year; LIKE is instant. Revisit only if it grows |
| Conversation capture | **no** | The harness owns the narrative; duplicating it couples the engine to one harness and doubles storage |

The one-line thesis: **pi journals the conversation; asset-engine journals the
asset events of the conversation, plus a pointer to the conversation.**

## 3. Data model (schema v4, additive)

```sql
CREATE TABLE sessions (
  session_id INTEGER PRIMARY KEY,
  session_uid TEXT NOT NULL UNIQUE, -- 15-char ulid-ish, cross-surface ref
  project TEXT, -- cwd / working dir of the session
  harness TEXT, -- pi | omp | claude | manual (optional)
  harness_session_id TEXT, -- pointer into the harness store, when known
  purpose TEXT, -- what the user was doing
  status TEXT NOT NULL DEFAULT 'open', -- open | closed
  opened_at TEXT NOT NULL,
  closed_at TEXT,
  meta TEXT -- JSON: {source_counts, …}
);

CREATE TABLE asset_events (
  event_id INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
  asset_id INTEGER REFERENCES assets(asset_id), -- NULL for note/query events
  kind TEXT NOT NULL, -- deposit | extract | read | note
  op TEXT, -- import | fetch | checkout | get | relate | text
  detail TEXT, -- JSON: dest/src paths, tags snapshot, counts
  purpose_note TEXT, -- per-event why ("slot: motif rose-window")
  source TEXT NOT NULL DEFAULT 'agent', -- agent | user
  created_at TEXT NOT NULL
);
CREATE INDEX idx_asset_events_session ON asset_events(session_id);
CREATE INDEX idx_asset_events_asset ON asset_events(asset_id);
```

Deliberately absent: no `parent_id`, no content column, no FTS shadow table.
The tag snapshot lives in `detail` (written at deposit time, ~10 short strings)
so "what did the asset contain *when it entered*" survives later retagging;
full current content is always one `get --bundle` away via `asset_id`.

### Relation to existing structures

| Existing | Records | Journal adds |
|---|---|---|
| `provenance` (11,882 rows, `harvested_by`) | where an asset came from | *when/why it moved*, with purpose |
| `work_parts` (55,452 rows) | asset ∈ work, role | asset ∈ **session**, direction + note |
| `relations.source` ('rule' everywhere) | relation origin | can take `'session'` for relates made mid-session |
| `collections` / `collection_assets` (0 rows) | curated baskets | sessions are auto-populated narrative baskets |
| `used_for` checkout note | consumption pointer | the queryable mirror of it |

## 4. Write path — hooks, not instrumentation

Four funnel points, each one `record_event(...)` call inside the function's
existing transaction (same pattern as `refresh_fts` after `commit`):

1. **`importer.import_paths`** — every deposit flows through here: `ae import`,
   MCP `import`, `fetch.fetch` (which calls it internally), `adopt`. One hook
   covers all deposit surfaces: kind=`deposit`, op=`import|fetch`, detail gets
   `{dest, src, tags:[…]}`, one event per item.
2. **`importer.checkout_paths`** — kind=`extract`, op=`checkout`, detail
   `{to, link, credits?}`. Supersedes nothing; `used_for` note stays.
3. **`search.asset_bundle` via `get`** — kind=`read`, op=`get`, recorded **only
   when a session is active** (bare CLI `get` without a session records
   nothing — no noise).
4. **`ae session note`** (and MCP) — kind=`note`: the "在储存之前做了什么"
   entries. The timeline reads: `extract plate-11.7` → `note: re-rendered light
   version in blender` → `deposit plate-11.7-light` (purpose_note: "slot:
   style, nocturne plates were dark").

### Active-session resolution

Explicit arg (`--session <uid|id>`, MCP `session` param) > `AE_SESSION` env >
newest `status='open'` row. Parallel agents disambiguate via the env var; the
resolution order is printed in `ae doctor` output so it's never a mystery.

### Verbs

CLI: `ae session open|note|close|annotate|list|show|assets|touched|gaps`.
MCP: one `session` tool with an `action` param, matching the existing
`db`/`works`/`tag` action-tool pattern (18 tools).

## 5. Ingestion — live, in-loop

The agent follows the SKILL workflow: `session open --project <cwd>` at the
start (or the first asset op opens one implicitly), `note`/`annotate` as work
progresses, deposits/extracts record automatically through the hooks,
`session close` at the end. Purpose can be written up-front ("building the
medieval-architecture chapter") or filled at close.

A retro ingestion mode — scanning harness session logs (`import-pi` over
`~/.pi/agent/sessions/`) and stitching engine calls back into the journal —
was considered and **dropped**. It has a discovery problem the journal should
not own: one machine may run several pi agents and other harnesses, sessions
number in the dozens per bucket, and identifying *the* session that touched
the engine means guessing across all of them. The agent that did the work is
the one that opens the journal. Missing purpose is handled by the gaps flow
, not by log archaeology. The `harness`/`harness_session_id` columns stay
as optional metadata — the agent can pass them when it knows them, which is
enough for a human to cross-reference by hand if ever needed.

## 6. Purpose capture and the ask-user flow

Purpose is the field most likely to be missing, so the design treats absence
as a *state to surface*, not a NULL to shrug at:

- `ae session gaps [--project …] [--since …] [--json]` — sessions with NULL
  purpose (open or closed), deposit/extract events without `purpose_note`,
  with counts and the event detail Every event prints its repair
  command — `annotate --event <id> --purpose "…"`;; the filters bind
  the whole purpose-less predicate, not just its empty-string branch).
- `ae session annotate <uid> --purpose "…" [--note "…"]` — fill it in.
  Purpose backfills retroactively: events written before the purpose existed
  inherit it, marked `purpose_inherited`.
- **The ask recipe (SKILL.md):** when the user finishes reviewing a project's
  assets — or whenever `gaps` is non-empty — the agent asks: *"N assets entered
  the library during <project> <dates>: <one-line list>. What were they for,
  and where did each come from?"* then writes the answers via `annotate`. This
  is pi's resume/custom-message idea translated: the journal *invites
  completion* instead of silently carrying holes.
- `--purpose` flags on `ae import`/`ae fetch`/`ae checkout` record intent at
  write time. `source` says WHO wrote the event, not whether it carries a
  purpose: hook events (deposit/extract/read) are `source='agent'` even with
  `--purpose`; `source='user'` marks the explicit note/annotate verbs. An
  explicit `--session <uid>` onto a CLOSED session is a post-hoc append
  across the seal boundary — it errors unless `--allow-closed`;
  note/annotate are user intent and stay allowed.

## 7. Query surface — the four questions

| Question | Command |
|---|---|
| While the user was doing X, what was extracted? | `ae session list --project <dir>` → `ae session show <uid>` (purpose + extract timeline) |
| What do those assets contain? | `ae session assets <uid> --json` (rows + tag snapshot + dims); per-asset detail: `ae get <ref> --bundle` |
| When X finished, what was added? | `ae session show <uid>` (deposit events + `closed_at`), or globally `ae session list --since 2026-12-01` |
| Reverse: everything known about one asset | `ae session touched <asset_id>` — all journal events: which sessions, purposes, directions |
| What's unexplained? | `ae session gaps` → ask → `annotate` |

`session show` renders the timeline: header (uid/project/harness/purpose/
status/dates), then events grouped extract→note→deposit with per-event
purpose_note and a one-line asset summary (name, tags, dims) resolved by join —
no content copying, the join does it.

## 8. Weight audit — why this doesn't bloat the framework

| Budget | Lines | Notes |
|---|---|---|
| `db.py` v4 migration | ~35 | Two tables + indexes, additive `_migrate_v4`, no reindex (no FTS change) |
| `session.py` (new module) | ~200 | record_event, active resolution, list/show/assets/touched/gaps/annotate |
| Hooks | ~30 | One call site each in import_paths / checkout_paths / get |
| `cli.py` dispatch | ~90 | Thin; logic lives in session.py |
| `mcp.py` | ~60 | One action-tool, matching existing pattern |
| Tests | ~100 | Hook tests, active-session resolution, gap flow |
| SKILL.md | ~45 | Session workflow section + ask recipe |

**~550 lines total, zero new dependencies, one new module** — smaller than
`fetch.py` + `sheet.py` combined, and it reuses every existing primitive
(import funnel, checkout funnel, bundle join, action-tool pattern, migration
pattern).

Explicitly **not** built:

1. **No conversation capture** — pointer columns (`harness`,
   `harness_session_id`) instead. The harness is the source of truth for "what
   the user did"; the engine for "what the assets are and why they moved".
2. **No tree/parentId** — flat append-only log.
3. **No JSONL on disk** — the DB is the journal; pi files are inputs.
4. **No FTS** — LIKE over hundreds of purpose strings is instant; the pi
   analogy would tempt an FTS table here, and it would be dead weight.
5. **No per-search recording by default** — `read` events only when a session
   is active; searches stay harness-side.
6. **No watcher/daemon** — synchronous writes inside existing transactions.
7. **No content duplication** — `asset_id` + tag snapshot; content resolves
   through the existing `get --bundle`.
8. **No harness-specific knowledge** — nothing reads a harness's log files;
   `harness`/`harness_session_id` are metadata the agent supplies, not a
   coupling.
9. **No retroactive harness-log ingestion** — considered in, dropped:
   discovery across multiple harnesses and session buckets is unreliable;
   live capture plus the gaps flow covers the need.

## 9. Phased delivery

1. **P0** — schema v4 + `session.py` + CLI/MCP verbs + the three hooks +
   tests. Live mode fully works end to end.
2. **P1** — the gaps/ask flow in SKILL.md (the purpose-completion recipe).
3. **P2** (optional) — `session find <text>` if journals outgrow LIKE;
   `relations.source='session'` for mid-session relates; privacy note for
   purpose text in exports.

## 10. Risks and open questions

- **Active-session ambiguity** with parallel agents: resolution order is
  explicit-arg > env > newest-open, and `doctor` prints it. Documented, not
  magic.
- **Purpose quality**: up-front purposes are guesses; the gaps flow is the
  upgrade path — an empty purpose is a visible state, not a silent hole.
- **`read` noise**: gated on active sessions only; if it still feels noisy,
  drop kind=`read` from the default `show` rendering (data stays).
- **Privacy**: purpose notes can quote user text. Local DB today; note it in
  the export docs when `ae export` learns sessions.

## 11. Naming

- Tables: `sessions`, `asset_events`.
- CLI noun: `ae session …` (subactions), `ae session touched <ref>` reverse.
- MCP tool: `session` with `action` param — the established action-tool
  pattern, keeping the surface at 18 tools.
- Event kinds: `deposit` / `extract` / `read` / `note`; sources:
  `agent` / `user`.

One sentence for the README when it ships:

> The engine journals what moved and why — extraction, deposit, purpose —
> session by session, the way a coding harness journals a conversation; the
> conversation stays where the harness keeps it, and the journal points at it.