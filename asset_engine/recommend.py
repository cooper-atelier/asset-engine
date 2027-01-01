"""The recommendation ladder — route + R0 + house render + events.

Decision 0011 / `docs/design/recommendation-architecture.md`: one pluggable
function ``score(state, candidates) -> ranked + confidence`` behind
``ae recommend`` / MCP ``recommend``. Four rungs, one contract: R0 (rules,
always available, the control arm), v0 (zero-shot StartLux-4B letter readout),
v1 (journal-LoRA), v2 (embedding recall). A rung differs only in who fills
``scores``; the engine owns recall, render, the event, and the router.

No module-scope MLX import — the model path is a subprocess in the StartLux
venv (or ``AE_REC_SERVER`` HTTP), so CI (ubuntu+windows, no macOS) stays
green with the no-model R0 tests.

Contract highlights (the review-round fixes):
- 25 candidates + ``none`` = 26 options (the StartLux kernel hard-caps a
  choice at 26; ``load_items`` silently skips >26-option rows);
- the served bytes are stored in the event (``render`` = the kernel row) —
  export never re-renders (tags/desc/rights mutate);
- candidates are seeded-shuffled before render (position-bias control),
  ``cand_order`` + ``seed`` recorded;
- resolution is batch-aware: a decision moment accepts a SET (moments average
  7.4 acceptances, max 24), windowed by event_id to the next recommend or
  session close;
- R0 fuses the engine's own tiers by reciprocal-rank fusion (search returns
  negative bm25, positive synthetic LIKE scores, and None — not a sum) plus
  a shrinkage-gated reuse term (0 below ~5 project repeats).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import string
import subprocess
import sys
import time
import urllib.request
from collections import Counter, defaultdict

from . import db as dbmod
from . import rules as rules_mod
from . import search as search_mod
from . import session as session_mod

RENDER_VER = 1
PROFILE_VER = 1
MAX_CANDIDATES = 25            # + none = 26 = the kernel's cap
LETTERS = string.ascii_uppercase
NONE_LETTER = "Z"
RRF_K = 60                     # reciprocal-rank fusion constant
W_AFF = 0.5                    # tag/profile affinity weight in R0
W_REUSE = 0.5                  # gated reuse weight at full strength
REUSE_MIN_REPEATS = 5           # below this many project repeats, reuse = 0
REUSE_RAMP = 10                 # repeats over the min that reach full weight
RETAKE_SEATS = 2                # max re-take seats in the candidate list
COLD_START_EVENTS = 3           # project events before v0 serves (shadow before)
TRAIN_MIN = 200                 # resolved recommends before v1 eligibility
CHECKPOINT_MIN = 60             # interim v1 checkpoint (book: 几十上百对)
SHARED_MIN = 50                 # paired-A/B minimum shared decisions
MODEL_SUBDIR = "models/asset-rec"
DEFAULT_MODEL_DIR = os.path.expanduser(
    "~/Documents/LLMs/StartLux-Decision-v1-4B")
DEFAULT_KERNEL_DIR = os.path.expanduser(
    "~/Documents/LLMs/StartLux-Decision-v1")
DEFAULT_VENV_PY = os.path.expanduser(
    "~/Documents/LLMs/StartLux-Decision-v1-venv/bin/python")
INSTRUCTIONS = (
    "Pick the candidate that best serves the task described by the evidence. "
    "Answer with one option letter. The option Z (none) means nothing in "
    "the list serves the task well enough to take."
)


# ------------------------------------------------------------------ model discovery

def model_dir() -> str | None:
    """AE_MODEL_DIR > models/asset-rec under the repo > the on-disk
    StartLux-Decision-v1-4B. None when nothing is installed."""
    env = os.environ.get("AE_MODEL_DIR")
    if env:
        return env if os.path.isdir(env) else None
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    local = os.path.join(repo, MODEL_SUBDIR)
    if os.path.isdir(local):
        return local
    return DEFAULT_MODEL_DIR if os.path.isdir(DEFAULT_MODEL_DIR) else None


def kernel_dir() -> str | None:
    env = os.environ.get("AE_REC_KERNEL")
    if env and os.path.isdir(env):
        return env
    return DEFAULT_KERNEL_DIR if os.path.isdir(DEFAULT_KERNEL_DIR) else None


def venv_python() -> str | None:
    env = os.environ.get("AE_REC_VENV")
    if env and os.path.exists(env):
        return env
    return DEFAULT_VENV_PY if os.path.exists(DEFAULT_VENV_PY) else None


def model_config() -> dict | None:
    """The model's decision_config.json — the letter_token_ids pin and the
    fitted temperatures live here (the check_tokenizer equivalent: the ids
    are pinned per model, so a readout can never silently read the wrong
    rows)."""
    d = model_dir()
    if not d:
        return None
    p = os.path.join(d, "decision_config.json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def model_installed() -> bool:
    d = model_dir()
    if not d:
        return False
    return bool(model_config()) and os.path.isdir(d)


def server_url() -> str | None:
    return os.environ.get("AE_REC_SERVER") or None


# ------------------------------------------------------------------ route

def _recommend_events(conn) -> list[dict]:
    rows = conn.execute(
        """SELECT event_id, session_id, op, detail, purpose_note, created_at
             FROM asset_events WHERE kind='recommend' ORDER BY event_id"""
    ).fetchall()
    out = []
    for r in rows:
        d = {}
        if r["detail"]:
            try:
                d = json.loads(r["detail"])
            except (ValueError, TypeError):
                d = {}
        out.append({"event_id": r["event_id"], "session_id": r["session_id"],
                    "op": r["op"], "detail": d,
                    "purpose_note": r["purpose_note"],
                    "created_at": r["created_at"]})
    return out


_COUNT_CACHE: dict = {}


def recommend_counts(conn) -> dict:
    """The router's counters in one pass — resolved/superseded/miss, per-model
    served counts, shadow-shared decisions. Memoized on (db path, max
    event_id, session count) so route() is not O(events) per call."""
    try:
        max_e = conn.execute("SELECT COALESCE(MAX(event_id),0) FROM asset_events").fetchone()[0]
        n_s = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        key = (conn.execute("PRAGMA database_list").fetchone()[2], max_e, n_s)
    except Exception:
        key = None
    if key is not None and _COUNT_CACHE.get("key") == key:
        return _COUNT_CACHE["val"]
    events = _recommend_events(conn)
    res = {"total": len(events), "accepted": 0, "miss": 0, "superseded": 0,
           "by_model": Counter(), "shared": 0, "resolved": 0}
    for e in events:
        model = (e["detail"] or {}).get("model") or e["op"] or "?"
        res["by_model"][model] += 1
        st = resolve_recommend(conn, e)
        res[st["status"]] = res.get(st["status"], 0) + 1
        # resolved = a settled verdict (accepted or a closed-window miss);
        # superseded and pending (open window) are not training samples
        if st["status"] in ("accepted", "miss"):
            res["resolved"] += 1
        d = e["detail"] or {}
        # paired: the challenger's vector and the control's, same call
        if d.get("scores") is not None and d.get("scores_r0") is not None:
            res["shared"] += 1
    val = {"total": res["total"], "accepted": res["accepted"],
           "miss": res["miss"], "superseded": res["superseded"],
           "resolved": res["resolved"], "shared": res["shared"],
           "by_model": dict(res["by_model"])}
    if key is not None:
        _COUNT_CACHE["key"] = key
        _COUNT_CACHE["val"] = val
    return val


def project_events(conn, project: str | None) -> int:
    if not project:
        return 0
    r = conn.execute(
        """SELECT COUNT(*) FROM asset_events e JOIN sessions s
             ON s.session_id = e.session_id WHERE s.project = ?""",
        (project,)).fetchone()
    return r[0] if r else 0


def project_accepted(conn, project: str | None) -> int:
    """Resolved recommends in this project with ≥1 accepted asset — the
    cold-start promotion signal."""
    if not project:
        return 0
    n = 0
    for e in _recommend_events(conn):
        d = e["detail"] or {}
        sess = conn.execute("SELECT project FROM sessions WHERE session_id=?",
                            (e["session_id"],)).fetchone()
        if not sess or sess[0] != project:
            continue
        st = resolve_recommend(conn, e)
        if st["status"] == "accepted":
            n += 1
    return n


def route(conn, project: str | None = None, model: str = "auto") -> dict:
    """(model_id, reason) + the counters that decided it. Deterministic —
    every input is a journal counter or a filesystem fact."""
    counts = recommend_counts(conn)
    installed = model_installed()
    cfg = model_config() or {}
    render_ver_ok = all(
        (e["detail"] or {}).get("render_ver") == RENDER_VER
        for e in _recommend_events(conn)
        if (e["detail"] or {}).get("model", "").startswith("v1"))
    base = {"counts": {k: v for k, v in counts.items() if k != "by_model"},
            "model_dir": model_dir(), "letter_ids_pinned":
            len(cfg.get("letter_token_ids") or []) == 26,
            "train_min": TRAIN_MIN, "checkpoint_min": CHECKPOINT_MIN,
            "shared_min": SHARED_MIN}
    if model not in ("auto", "shadow"):
        return {"model": "r0" if model in ("r0", "none") else model,
                "reason": "override", **base}
    if model == "shadow":
        best = "r0" if not installed else "v0"
        return {"model": best, "reason": "shadow-serve", **base}
    if not installed:
        return {"model": "r0", "reason": "no-weights", **base}
    if not render_ver_ok and counts["by_model"].get("v1", 0):
        return {"model": "v0", "reason": "render-bump", **base}
    if project:
        pe = project_events(conn, project)
        if pe < COLD_START_EVENTS and project_accepted(conn, project) == 0:
            return {"model": "v0", "reason": "project-cold (r0 serves, "
                    "v0 shadows)", "project_events": pe, **base}
    if counts["resolved"] < TRAIN_MIN:
        return {"model": "v0",
                "reason": f"collecting ({counts['resolved']}/{TRAIN_MIN})",
                **base}
    return {"model": "v0", "reason": "default", **base}


# ------------------------------------------------------------------ profile

def _window_events(conn, project: str | None, limit: int = 200) -> list[dict]:
    sql = """SELECT e.event_id, e.kind, e.op, e.asset_id, e.detail,
                    e.purpose_note, e.created_at, s.session_id
               FROM asset_events e JOIN sessions s ON s.session_id=e.session_id
              WHERE 1=1"""
    args: list = []
    if project:
        sql += " AND s.project = ?"
        args.append(project)
    sql += " ORDER BY e.event_id DESC LIMIT ?"
    args.append(limit)
    out = []
    for r in conn.execute(sql, args):
        d = {}
        if r["detail"]:
            try:
                d = json.loads(r["detail"])
            except (ValueError, TypeError):
                d = {}
        out.append(dict(r, detail=d))
    return list(reversed(out))


def build_profile(conn, project: str | None) -> dict:
    """The [PROFILE] block's data: tag tendencies with the contamination
    guards (distinct-session weighting, >50%-of-sessions tags downweighted,
    recency decay), NIR step-2 representative taken assets, and the recent
    event trail. src: project | global | empty."""
    events = _window_events(conn, project)
    taken = [e for e in events if e["kind"] in ("extract", "deposit")
             and e["asset_id"] is not None]
    if not taken:
        return {"src": "empty", "project": project, "sessions": 0,
                "tags": [], "reps": [], "recent": _recent_lines(events, 6)}
    n_sessions = len({e["session_id"] for e in taken})
    # tag weights: distinct-session presence x recency decay
    tag_sessions: dict[str, set] = defaultdict(set)
    tag_weight: Counter = Counter()
    last_seen: dict[int, int] = {}
    for i, e in enumerate(taken):
        age = len(taken) - i          # 0 = most recent
        decay = 1.0 / (1.0 + age / 20.0)
        for t in session_mod.tag_snapshot(conn, e["asset_id"]):
            tag_sessions[t].add(e["session_id"])
            tag_weight[t] += decay
    # a tag present in >50% of window sessions is a project constant, not
    # a preference — downweight it
    tags = []
    for t, w in tag_weight.most_common(40):
        frac = len(tag_sessions[t]) / max(1, n_sessions)
        if frac > 0.5:
            w *= 0.3
        tags.append((t, round(w, 3)))
    tags.sort(key=lambda x: -x[1])
    # NIR step 2: up to 5 representative taken assets (frequency x recency)
    freq: Counter = Counter(e["asset_id"] for e in taken)
    reps = []
    for aid, n in freq.most_common(12):
        if len(reps) >= 5:
            break
        row = conn.execute(
            """SELECT a.asset_id, a.kind, a.ext, a.width, a.height,
                      (SELECT l.path FROM locations l WHERE l.asset_id=a.asset_id
                        AND l.is_primary=1 LIMIT 1) AS path
                 FROM assets a WHERE a.asset_id=?""", (aid,)).fetchone()
        if row is None:
            continue
        reps.append({"asset_id": aid, "kind": row["kind"],
                     "name": os.path.basename(row["path"] or ""),
                     "times_taken": n})
    return {"src": "project" if project else "global", "project": project,
            "sessions": n_sessions, "tags": tags[:8], "reps": reps,
            "recent": _recent_lines(events, 6)}


def _recent_lines(events: list[dict], n: int) -> list[str]:
    out = []
    for e in events[-n:]:
        d = e["detail"] or {}
        if e["kind"] == "extract":
            name = os.path.basename(d.get("path") or "")
            out.append(f'extract {name or e["asset_id"]}')
        elif e["kind"] == "deposit":
            n_assets = d.get("assets") or d.get("count") or "?"
            out.append(f"deposit {n_assets} assets")
        elif e["kind"] == "note":
            txt = (e["purpose_note"] or d.get("text") or "")[:60]
            out.append(f'note "{txt}"' if txt else "note")
        elif e["kind"] == "recommend":
            out.append(f'recommend "{(e["purpose_note"] or "")[:40]}"')
        else:
            out.append(e["kind"])
    return out


# ------------------------------------------------------------------ R0

def _tier_ranks(rows: list[dict]) -> dict[str, dict[int, int]]:
    """The engine's own tiers, by row order. search() returns negative bm25
    for FTS rows, positive synthetic scores for the LIKE tier, None for the
    rest — three regimes, not a sum, so R0 fuses by rank."""
    fts: dict[int, int] = {}
    like: dict[int, int] = {}
    for i, r in enumerate(rows):
        aid = r["asset_id"]
        if r.get("score_parts") is not None:
            fts[aid] = i
        elif r.get("score") is not None:
            like[aid] = i
    return {"fts": fts, "like": like}


def _rrf(rank: dict[int, int], k: int = RRF_K) -> dict[int, float]:
    return {aid: 1.0 / (k + pos) for aid, pos in rank.items()}


def reuse_stats(conn, project: str | None, current_session: int | None) -> dict:
    """Project reuse rate with shrinkage gating: repeats below
    REUSE_MIN_REPEATS give weight 0 (measured: 96 assets ever co-occur,
    35% reuse in one project, 0/44 in the busiest). `taken` = assets taken
    in PRIOR sessions of the project (retake seats); `current` = taken in
    the session the recommend runs in (hard-excluded — no point
    recommending what you just took)."""
    out = {"weight": 0.0, "taken": {}, "current": set(), "repeats": 0}
    if not project:
        return out
    sess_rows = conn.execute(
        "SELECT session_id FROM sessions WHERE project=?", (project,)).fetchall()
    sess_ids = {r[0] for r in sess_rows}
    if not sess_ids:
        return out
    ph = ",".join("?" * len(sess_ids))
    counts: Counter = Counter()
    current: set[int] = set()
    for r in conn.execute(
            f"""SELECT asset_id, session_id FROM asset_events
                 WHERE kind IN ('extract','deposit') AND asset_id IS NOT NULL
                   AND session_id IN ({ph})""", sorted(sess_ids)):
        counts[r[0]] += 1
        if current_session is not None and r[1] == current_session:
            current.add(r[0])
    repeats = sum(n - 1 for aid, n in counts.items() if n > 1)
    out["repeats"] = repeats
    out["current"] = current
    if repeats >= REUSE_MIN_REPEATS:
        out["weight"] = W_REUSE * min(1.0, (repeats - REUSE_MIN_REPEATS + 1)
                                      / REUSE_RAMP)
        # retake seats: the most-reused assets first
        seats = sorted(((-n, aid) for aid, n in counts.items()
                        if n > 1 and aid not in current))
        out["taken"] = {aid: i for i, (_, aid) in enumerate(seats[:RETAKE_SEATS * 3])}
    return out


def r0_scores(conn, rows: list[dict], query: str | None, profile: dict,
              reuse: dict) -> list[float]:
    """RRF over the engine's tiers + tag/profile affinity + gated reuse.
    Returns one float per row, aligned with `rows`."""
    tiers = _tier_ranks(rows)
    fused: dict[int, float] = defaultdict(float)
    for tier in ("fts", "like"):
        for aid, s in _rrf(tiers[tier]).items():
            fused[aid] += s
    # the LIKE tier only fires when the FTS tier is thin — lambda weights it
    # in rather than doubling every row
    q_terms = set(query.lower().split()) if query else set()
    prof_tags = {t for t, _ in (profile.get("tags") or [])}
    aff: dict[int, float] = {}
    for r in rows:
        aid = r["asset_id"]
        tags = {t.lower() for t in (r.get("tags") or [])}
        overlap = len(tags & q_terms) if q_terms else 0
        prof = len(tags & prof_tags)
        v = 0.0
        if overlap:
            v += min(1.0, overlap / 2.0)
        if prof:
            v += min(1.0, prof / 3.0)
        if v:
            aff[aid] = v
    for aid, v in aff.items():
        fused[aid] += W_AFF * v
    # reuse: gated seats, position-decayed within the seat list
    for aid, seat in (reuse.get("taken") or {}).items():
        fused[aid] += reuse["weight"] * (1.0 / (1.0 + seat))
    return [fused.get(r["asset_id"], 0.0) for r in rows]


# ------------------------------------------------------------------ render

def _row_text(r: dict, desc: str | None, root_dir: str | None) -> str:
    """One candidate line — the sheet label's discipline: id, kind, dims,
    license, root/dir, ≤6 tags, desc ≤60 chars. Missing fields print '-'."""
    parts = [str(r["asset_id"]), r.get("kind") or "-"]
    w, h = r.get("width"), r.get("height")
    parts.append(f"{w}×{h}" if w and h else "-")
    parts.append(r.get("license") or "no-license")
    parts.append(root_dir or "-")
    tags = (r.get("tags") or [])[:6]
    parts.append(",".join(tags) if tags else "-")
    if desc:
        d = desc if len(desc) <= 60 else desc[:59] + "…"
        parts.append(d)
    return "  ".join(parts)


def render_state(profile: dict, query: str | None, filters: dict | None,
                 excluded_free: list[str] | None) -> str:
    lines = ["[PROFILE]", f"  src={profile.get('src', 'empty')}"
             + (f" project={profile['project']}" if profile.get("project") else "")
             + f" sessions={profile.get('sessions', 0)}"]
    tags = profile.get("tags") or []
    if tags:
        lines.append("  tags: " + ", ".join(f"{t}({w})" for t, w in tags))
    reps = profile.get("reps") or []
    if reps:
        lines.append("  reps: " + ", ".join(
            f'#{r["asset_id"]} {r["name"]}' + (f"(×{r['times_taken']})"
             if r["times_taken"] > 1 else "") for r in reps))
    recent = profile.get("recent") or []
    if recent:
        lines.append("[RECENT]")
        lines += [f"  {r}" for r in recent]
    lines.append(f"[QUERY]   {query or '(none)'}")
    fparts = [f"{k}={v}" for k, v in (filters or {}).items()
              if v not in (None, False, [], {}) and k not in ("query", "limit")]
    if fparts:
        lines.append("[FILTERS] " + "  ".join(fparts))
    if excluded_free:
        lines.append("[EXCLUDED] " + ", ".join(excluded_free))
    return "\n".join(lines)


def build_row(conn, rows: list[dict], query: str | None, profile: dict,
              filters: dict | None, excluded_free: list[str] | None,
              seed: int) -> tuple[dict, list[dict], list[int]]:
    """The kernel row + the rendered order + the shuffle permutation.
    Candidates are seeded-shuffled before letters are assigned
    (position-bias control, book ch07); the engine maps letters back
    through `cand_order`, and the model-reorder path maps option positions
    back through `order` (options[i] is rows[order[i]], not rows[i])."""
    descs = _descs_for(conn, [r["asset_id"] for r in rows])
    root_dirs = _root_dirs_for(conn, [r["asset_id"] for r in rows])
    order = list(range(len(rows)))
    random.Random(seed).shuffle(order)
    cand_order = []
    options = []
    for i, idx in enumerate(order):
        r = rows[idx]
        letter = LETTERS[i]
        text = _row_text(r, descs.get(r["asset_id"]),
                         root_dirs.get(r["asset_id"]))
        options.append({"id": letter, "criterion": text})
        cand_order.append({"letter": letter, "asset_id": r["asset_id"],
                           "rank": i})
    options.append({"id": NONE_LETTER, "criterion": "none"})
    row = {"type": "choice",
           "state": render_state(profile, query, filters, excluded_free),
           "instructions": INSTRUCTIONS,
           "options": options}
    return row, cand_order, order


def _descs_for(conn, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    ph = ",".join("?" * len(ids))
    out = {}
    for r in conn.execute(
            f"""SELECT asset_id,
                       json_extract(meta, '$.manifest_desc') AS md,
                       (SELECT body FROM texts WHERE texts.asset_id=assets.asset_id
                          LIMIT 1) AS body
                  FROM assets WHERE asset_id IN ({ph})""", ids):
        d = r["md"] or r["body"]
        if d:
            # collapse ALL whitespace — a body head's \n\n would otherwise
            # print as a double space and break the row's field discipline
            out[r["asset_id"]] = " ".join(d.split())[:200]
    return out


def _root_dirs_for(conn, ids: list[int]) -> dict[int, str]:
    """root_name/<dir of the primary path> — the segment context. The root
    is stripped by its PATH (the name is a slug that need not appear in
    the path — splitting on the name yielded `company_anime/Users/dino`)."""
    if not ids:
        return {}
    ph = ",".join("?" * len(ids))
    out = {}
    for r in conn.execute(
            f"""SELECT l.asset_id, l.path, ro.name AS root, ro.path AS root_path
                  FROM locations l LEFT JOIN roots ro ON ro.root_id=l.root_id
                 WHERE l.is_primary=1 AND l.asset_id IN ({ph})""", ids):
        path = r["path"] or ""
        root = r["root"] or ""
        rp = r["root_path"] or ""
        rel = path
        if rp and path.startswith(rp):
            rel = path[len(rp):].lstrip("/")
        parts = [p for p in rel.split("/")[:-1] if p not in (".", "")]
        out[r["asset_id"]] = (root + "/" + "/".join(parts[:2])) if root \
            else "/".join(parts[:2])
    return out


def render_hash(row: dict) -> str:
    return hashlib.sha256(
        json.dumps(row, ensure_ascii=False, sort_keys=True)
        .encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------------------ excludes

def parse_excludes(exclude: list[str] | str | None) -> tuple[dict, list[str]]:
    """`--exclude orient=square --exclude tag:nocturne --exclude 水印版` →
    (structured filters the engine enforces, free text for the prompt).
    The grammar exists because free text cannot be a hard filter: the tags
    table has no watermark row, so 水印版 would die in the prompt while the
    user believes it is enforced."""
    struct: dict = {}
    free: list[str] = []
    if exclude is None:
        return struct, free
    if isinstance(exclude, str):
        exclude = [exclude]
    for ex in exclude:
        ex = ex.strip()
        if not ex:
            continue
        low = ex.lower()
        if low.startswith("tag:") or low.startswith("subject:"):
            struct.setdefault("tags", []).append(ex)
        elif low.startswith("orient="):
            struct["orient"] = ex.split("=", 1)[1]
        elif low.startswith("license="):
            struct["license"] = ex.split("=", 1)[1]
        elif low.startswith("kind="):
            struct["kind"] = ex.split("=", 1)[1]
        elif low == "media":
            struct["media"] = True
        elif low == "square":
            struct["orient"] = "square"
        else:
            free.append(ex)
    return struct, free


# ------------------------------------------------------------------ event + resolution

def record_recommend(conn, sess, row: dict, cand_ids: list[int],
                     cand_order: list[dict], scores: list[float] | None,
                     scores_r0: list[float], model: str, reason: str,
                     query: str | None, filters: dict | None,
                     excluded: dict | None, profile_src: str,
                     seed: int, k: int, explore: list[int] | None = None,
                     tokens: int | None = None) -> int | None:
    """The keystone event. asset_id NULL, purpose_note = the query (the
    resolution join), the full row stored (drift fix), R0's vector always
    (control arm). Returns event_id, or None with no session."""
    if sess is None:
        return None
    detail = {
        "query": query, "filters": filters or {}, "k": k,
        "candidates": cand_ids, "cand_order": cand_order, "seed": seed,
        "scores": scores, "scores_r0": scores_r0,
        "excluded": excluded, "profile_src": profile_src,
        "project_events_at_call": project_events(
            conn, (sess["project"] if isinstance(sess, dict)
                   else sess["project"])),
        "render_ver": RENDER_VER, "profile_ver": PROFILE_VER,
        "model": model, "route_reason": reason,
        "render": row, "render_hash": render_hash(row),
    }
    if tokens is not None:
        detail["tokens"] = tokens
    if explore:
        detail["explore"] = explore
    op = "rerank" if model not in ("r0", "none") else "rules"
    return session_mod.record_event(
        conn, "recommend", op=op, asset_id=None, detail=detail,
        purpose_note=query, session=sess, implicit=False)


def resolve_recommend(conn, e: dict) -> dict:
    """Batch-aware resolution by event_id window: accepted = every
    extract/deposit of a candidate between this recommend and the next one
    (or session close). `e` is a row from _recommend_events(). event_id is
    the window bound — created_at is second-granular and a session can hold
    21 extracts in one second."""
    detail = e.get("detail") or {}
    cands = sorted(detail.get("candidates") or [])
    sess_id = e["session_id"]
    eid = e["event_id"]
    nxt = conn.execute(
        """SELECT MIN(event_id) FROM asset_events
            WHERE session_id=? AND kind='recommend' AND event_id>?""",
        (sess_id, eid)).fetchone()[0]
    closed_at = conn.execute(
        "SELECT closed_at FROM sessions WHERE session_id=?",
        (sess_id,)).fetchone()[0]
    ph = ",".join("?" * len(cands)) if cands else "NULL"
    bound = "AND event_id<?" if nxt is not None else ""
    args: list = [sess_id, eid] + ([nxt] if nxt is not None else []) + cands
    seen: list[int] = []
    for r in conn.execute(
            f"""SELECT asset_id FROM asset_events
                 WHERE session_id=? AND kind IN ('extract','deposit')
                   AND event_id>? {bound} AND asset_id IN ({ph})
                 ORDER BY event_id""", args):
        if r[0] not in seen:
            seen.append(r[0])
    if seen:
        status = "accepted"
    elif nxt is not None:
        status = "superseded"
    elif closed_at:
        status = "miss"
    else:
        status = "pending"   # open session, window still running
    return {"status": status, "accepted": seen,
            "negatives": [c for c in (detail.get("candidates") or [])
                          if c not in seen],
            "window_end": nxt, "closed": bool(closed_at),
            "event_id": eid}


def resolution_scan(conn, project: str | None = None) -> list[dict]:
    """Every recommend event resolved, in one ordered pass (the export's and
    `session show`'s source)."""
    out = []
    for e in _recommend_events(conn):
        if project:
            sess = conn.execute("SELECT project FROM sessions WHERE session_id=?",
                                (e["session_id"],)).fetchone()
            if not sess or sess[0] != project:
                continue
        st = resolve_recommend(conn, e)
        st["event_id"] = e["event_id"]
        st["session_id"] = e["session_id"]
        st["model"] = (e["detail"] or {}).get("model")
        st["query"] = e["purpose_note"]
        st["created_at"] = e["created_at"]
        out.append(st)
    return out


# ------------------------------------------------------------------ scorer (v0+)

_ONE_SHOT = r"""
import json, sys
from startlux_decision.mlx_model import MLXDecision
model_dir, row = json.loads(sys.stdin.read())
m = MLXDecision(model_dir)
answers, usage = m.decide(row["state"], {"pick": {
    "type": row["type"], "instructions": row["instructions"],
    "criteria": {o["id"]: o["criterion"] for o in row["options"]}}})
print(json.dumps({"answers": answers, "usage": usage}, ensure_ascii=False))
"""


def model_score(row: dict, timeout: int = 300) -> dict | None:
    """One forward pass over the option letters. AE_REC_SERVER (the
    persistent StartLux server) when set, else a one-shot subprocess in the
    StartLux venv. Returns {pick, confidence, probabilities, ms} or None
    when no model path exists."""
    t0 = time.monotonic()
    url = server_url()
    if url:
        spec = {"type": row["type"], "instructions": row["instructions"],
                "criteria": {o["id"]: o["criterion"] for o in row["options"]}}
        body = json.dumps({"state": row["state"],
                           "questions": {"pick": spec}}).encode("utf-8")
        req = urllib.request.Request(
            url.rstrip("/") + "/v1/systemone", data=body,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                out = json.loads(resp.read().decode("utf-8"))
        except (OSError, ValueError):
            return None
        ans = (out.get("answers") or {}).get("pick") or {}
    else:
        py = venv_python()
        d = model_dir()
        kd = kernel_dir()
        if not py or not d or not kd:
            return None
        try:
            # the kernel is a source tree, not a venv install — PYTHONPATH
            # (the venv only carries mlx_lm and friends)
            proc = subprocess.run(
                [py, "-c", _ONE_SHOT],
                input=json.dumps([d, row], ensure_ascii=False),
                capture_output=True, text=True, timeout=timeout,
                env={**os.environ, "PYTHONPATH": kd})
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        try:
            out = json.loads(proc.stdout)
        except ValueError:
            return None
        ans = (out.get("answers") or {}).get("pick") or {}
    probs = ans.get("probabilities") or {}
    if not probs:
        return None
    usage = out.get("usage") or {}
    return {"pick": ans.get("choice"),
            "confidence": ans.get("confidence"),
            "probabilities": probs,
            "tokens": usage.get("input_tokens"),
            "ms": round((time.monotonic() - t0) * 1000, 1)}


# ------------------------------------------------------------------ the surface

def recommend(conn, query: str | None, *, k: int = MAX_CANDIDATES,
              model: str = "auto", session=None, project: str | None = None,
              filters: dict | None = None,
              exclude: list[str] | str | None = None,
              explore: int = 0, seed: int | None = None,
              overfetch: int = 50) -> dict:
    """The one call surface. Recall (search) → R0 → render → model (when
    routed) → event (when a session is open) → response."""
    t0 = time.monotonic()
    # session: explicit ref → strict resolve-or-open; None → resolve (the
    # event needs an open session, the ranking does not)
    if session is not None:
        sess = session_mod.resolve_or_open(conn, session)
    else:
        sess = session_mod.resolve(conn)
    if project is None:
        project = (sess["project"] if sess is not None else None) or os.getcwd()
    filters = dict(filters or {})
    struct, free = parse_excludes(exclude)
    for key, val in struct.items():
        if key == "tags":
            filters["tags"] = list(filters.get("tags") or []) + val
        else:
            filters.setdefault(key, val)
    # recall: the engine's own search, over-fetched and diversity-folded
    rows = search_mod.search(conn, query=query,
                             limit=max(k, overfetch), diverse=True,
                             **{f: v for f, v in filters.items()
                                if f in _SEARCH_FILTER_NAMES})
    profile = build_profile(conn, project)
    reuse = reuse_stats(conn, project,
                        sess["session_id"] if sess is not None else None)
    # hard exclusion: taken in THIS session's window (retake seats are
    # prior-session reuse, a different window)
    if reuse["current"]:
        rows = [r for r in rows if r["asset_id"] not in reuse["current"]]
    r0 = r0_scores(conn, rows, query, profile, reuse)
    order = sorted(range(len(rows)), key=lambda i: -r0[i])
    rows = [rows[i] for i in order]
    r0 = [r0[i] for i in order]
    # explore seats: ε journal-unseen assets by tag overlap
    explore_ids: list[int] = []
    if explore > 0:
        seen = {r["asset_id"] for r in rows}
        explore_ids = _explore_seats(conn, query, seen, explore)
        for aid in explore_ids:
            r = _row_for(conn, aid)
            if r is not None:
                rows.append(r)
                r0.append(r0[-1] * 0.5 if r0 else 0.0)
    rows = rows[:k]
    r0 = r0[:k]
    if seed is None:
        seed = int.from_bytes(os.urandom(4), "big")
    row, cand_order, order = build_row(conn, rows, query, profile, filters,
                                       free, seed)
    cand_ids = [r["asset_id"] for r in rows]
    # route + model. `scores` = the challenger's probs whenever a model ran
    # (serving or shadowing); `scores_r0` is always the control vector —
    # the pair is what the router's win-rate reads.
    rt = route(conn, project=project, model=model)
    served_model = rt["model"]
    cold = rt["reason"].startswith("project-cold")
    if cold:
        served_model = "r0"      # R0 serves; v0 scores in shadow
    scores = None
    probs_by_letter: dict[str, float] = {}
    ms_tokens = None
    want_model = (served_model in ("v0", "v1") or model == "shadow"
                  or (cold and model == "auto"))
    if want_model:
        ms = model_score(row)
        if ms is None and served_model in ("v0", "v1"):
            # no model path despite the route (venv gone, server down) —
            # degrade to R0, say so
            served_model = "r0"
            rt["reason"] += " (model degraded: no model path)"
        elif ms is not None:
            scores = [ms["probabilities"].get(o["id"], 0.0)
                      for o in row["options"]]
            probs_by_letter = ms["probabilities"]
            ms_tokens = ms.get("tokens")
    # served order: model probs descending when the model SERVES (cold
    # shadow keeps R0's order, flags none), else R0 order
    served = rows
    if probs_by_letter and served_model in ("v0", "v1"):
        keyed = []
        for i, o in enumerate(row["options"]):
            if o["id"] == NONE_LETTER:
                continue
            # option position i -> row index order[i] (the shuffle)
            keyed.append((probs_by_letter.get(o["id"], 0.0), order[i]))
        keyed.sort(key=lambda x: -x[0])
        served = [rows[i] for _, i in keyed]
    r0_by_id = {r["asset_id"]: s for r, s in zip(rows, r0)}
    letter_by_id = {c["asset_id"]: c["letter"] for c in cand_order}
    ranked = []
    for pos, r in enumerate(served):
        aid = r["asset_id"]
        letter = letter_by_id.get(aid)
        why = list(r.get("why") or [])
        if aid in (reuse.get("taken") or {}):
            why.append("reuse-seat")
        if aid in explore_ids:
            why.append("explore")
        ranked.append({
            "rank": pos, "letter": letter, "asset_id": aid,
            "kind": r.get("kind"), "name": r.get("name"),
            "path": r.get("path"), "license": r.get("license"),
            "score": r.get("score"),
            "r0": round(r0_by_id.get(aid, 0.0), 4),
            "p": round(probs_by_letter[letter], 4)
            if letter and letter in probs_by_letter else None,
            "curated": bool(r.get("curated")), "why": why,
        })
    none_p = probs_by_letter.get(NONE_LETTER)
    event_id = record_recommend(
        conn, sess, row, cand_ids, cand_order, scores,
        [round(x, 4) for x in r0], served_model,
        rt["reason"], query, filters,
        {"structured": struct, "free": free} if (struct or free) else None,
        profile.get("src", "empty"), seed, k, explore_ids or None,
        tokens=ms_tokens)
    conn.commit()
    out = {
        "query": query, "model": served_model, "reason": rt["reason"],
        "k": k, "seed": seed, "render_ver": RENDER_VER,
        "profile_src": profile.get("src", "empty"),
        "project": project,
        "event_id": event_id,
        "none_probability": none_p,
        "abstain": bool(none_p is not None and none_p >= 0.5),
        "tokens": ms_tokens,
        "rows": ranked,
        "hints": [],
        "ms": round((time.monotonic() - t0) * 1000, 1),
    }
    if event_id is None:
        out["hints"].append("no open session — ranking served, nothing "
                            "journaled (ae session open)")
    if none_p is not None and none_p >= 0.5:
        out["hints"].append(
            f"model leans none ({none_p:.2f}) — verify the query covers "
            "the corpus before trusting the abstention")
    if cold:
        out["hints"].append("cold project — R0 serves, v0 shadows; "
                            f"{rt.get('project_events', 0)} project events")
    elif scores is not None and served_model == "r0":
        out["hints"].append("shadow — v0 scored the same candidates "
                            "(paired decision recorded)")
    return out


_SEARCH_FILTER_NAMES = {
    "kind", "category", "tags", "tag_ns", "tag_not", "license", "media",
    "hero", "curated", "publishable", "status", "lifecycle", "topic",
    "project", "root", "subtype", "exclude_kind", "orient", "min_width",
    "max_width", "min_height", "max_height", "rating_min", "era", "medium",
}


def _row_for(conn, aid: int) -> dict | None:
    row = conn.execute(
        """SELECT a.asset_id, a.kind, a.category, a.ext, a.width, a.height,
                  (SELECT r.license FROM rights r WHERE r.asset_id=a.asset_id)
                    AS license,
                  COALESCE((SELECT l.path FROM locations l
                             WHERE l.asset_id=a.asset_id AND l.is_primary=1
                             LIMIT 1), '') AS path
             FROM assets a WHERE a.asset_id=?""", (aid,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["tags"] = [t["name"] if not t.get("namespace")
                 else f'{t["namespace"]}:{t["name"]}'
                 for t in dbmod.tags_of(conn, aid)]
    d["name"] = os.path.basename(d["path"])
    d["score"] = None
    return d


def _explore_seats(conn, query: str | None, seen: set[int],
                   eps: int) -> list[int]:
    """ε journal-unseen assets by tag overlap with the query — the
    cold-start slot (§3.2), cited to exploration, not NIR."""
    if eps <= 0:
        return []
    terms = [t.lower() for t in (query or "").split()]
    if not terms:
        return []
    out: list[int] = []
    journaled = {r[0] for r in conn.execute(
        "SELECT DISTINCT asset_id FROM asset_events WHERE asset_id IS NOT NULL")}
    for r in conn.execute(
            """SELECT at.asset_id, COUNT(*) AS n FROM asset_tags at
                 JOIN tags t ON t.tag_id=at.tag_id
                WHERE at.asset_id NOT IN (SELECT asset_id FROM asset_events
                                           WHERE asset_id IS NOT NULL)
                GROUP BY at.asset_id ORDER BY n DESC LIMIT 200"""):
        if len(out) >= eps:
            break
        aid = r[0]
        if aid in seen or aid in journaled:
            continue
        tags = {t["name"].lower() for t in dbmod.tags_of(conn, aid)}
        if tags & set(terms):
            out.append(aid)
    return out


# ------------------------------------------------------------------ search hook

def record_search_event(conn, query: str | None, filters: dict | None,
                        top_ids: list[int], session=None) -> int | None:
    """§1.5 — on from day 0: a `note` event (op='search') when a session is
    open, top-10 ids, deduped against an identical (query, filters) already
    recorded in the session. The pre-recommend era has no record of what
    was searched, and today's replay is not truth (index rebuilt at v5)."""
    sess = session_mod.resolve(conn, session)
    if sess is None or not query:
        return None
    filt = {k: v for k, v in (filters or {}).items()
            if v not in (None, False, [], {}, 0)}
    detail = {"query": query, "filters": filt, "top_ids": top_ids[:10]}
    # dedupe: identical (query, filters) within the session
    for r in conn.execute(
            """SELECT detail FROM asset_events
                WHERE session_id=? AND kind='note' AND op='search'
                ORDER BY event_id DESC LIMIT 20""", (sess["session_id"],)):
        try:
            d = json.loads(r["detail"] or "{}")
        except (ValueError, TypeError):
            continue
        if d.get("query") == query and d.get("filters") == filt:
            return None
    eid = session_mod.record_event(
        conn, "note", op="search", asset_id=None, detail=detail,
        purpose_note=query, session=sess, implicit=False)
    if eid is not None:
        # the hook owns its commit: record_event never commits (the
        # caller's transaction covers it), and search_payload — the only
        # caller — has no transaction of its own. Without this the CLI's
        # close rolled every search event back (the real-DB smoke lost
        # all of them).
        conn.commit()
    return eid


# ------------------------------------------------------------------ export

def export_for_train(conn, out_path: str | None = None,
                     project: str | None = None, since: str | None = None,
                     fmt: str = "jsonl") -> dict:
    """§1.6 — the training-data builder. Per resolved recommend event: the
    STORED render (never re-rendered), the soft target distribution over
    accepted letters, negatives, and the control-arm R0 vector. 10–20% dev
    split is the trainer's job (temporal holdout); this emits the pool."""
    scans = resolution_scan(conn, project=project)
    by_eid = {x["event_id"]: x for x in _recommend_events(conn)}
    lines = []
    n_acc = n_miss = n_sup = 0
    for st in scans:
        e = by_eid[st["event_id"]]
        if since and (e["created_at"] or "") < since:
            continue
        d = e["detail"] or {}
        if st["status"] == "accepted":
            n_acc += 1
        elif st["status"] == "miss":
            n_miss += 1
        else:
            n_sup += 1
        order_by_letter = {c["letter"]: c["asset_id"]
                           for c in d.get("cand_order") or []}
        id_to_letter = {v: k for k, v in order_by_letter.items()}
        accepted_letters = [id_to_letter[a] for a in st["accepted"]
                            if a in id_to_letter]
        shares = Counter(accepted_letters)
        total = sum(shares.values()) or 1
        target = {L: round(shares.get(L, 0) / total, 4) for L in
                  id_to_letter.values()}
        rec = {
            "event_id": st["event_id"], "session_id": st["session_id"],
            "query": e["purpose_note"], "model": d.get("model"),
            "render_ver": d.get("render_ver"), "render_hash":
            d.get("render_hash"),
            "state": (d.get("render") or {}).get("state"),
            "instructions": (d.get("render") or {}).get("instructions"),
            "options": (d.get("render") or {}).get("options"),
            "cand_order": d.get("cand_order"),
            "candidates": d.get("candidates"),
            "target": target, "target_letters": accepted_letters,
            "negatives": [id_to_letter[a] for a in st["negatives"]
                          if a in id_to_letter],
            "scores_r0": d.get("scores_r0"),
            "excluded": d.get("excluded"),
            "profile_src": d.get("profile_src"),
            "status": st["status"], "created_at": e["created_at"],
        }
        if fmt == "startlux":
            rec = {"state": rec["state"],
                   "questions": {"pick": {
                       "type": "choice",
                       "instructions": rec["instructions"],
                       "criteria": {o["id"]: o["criterion"]
                                    for o in rec["options"] or []}}},
                   "target": rec["target"],
                   "meta": {k: rec[k] for k in
                            ("event_id", "session_id", "query", "model",
                             "render_ver", "render_hash", "status",
                             "cand_order", "candidates", "scores_r0",
                             "excluded", "profile_src", "created_at")}}
        lines.append(json.dumps(rec, ensure_ascii=False))
    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + ("\n" if lines else ""))
    return {"events": len(lines), "accepted": n_acc, "miss": n_miss,
            "superseded": n_sup, "out": out_path, "format": fmt,
            "lines": lines if not out_path else None}