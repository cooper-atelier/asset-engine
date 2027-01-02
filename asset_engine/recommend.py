"""The recommendation ladder — route + R0 + house render + events.

Decision 0011 (the design doc lives local under docs/design/ — the
shipped tree carries no docs/): one pluggable
function ``score(state, candidates) -> ranked + confidence`` behind
``ae recommend`` / MCP ``recommend``. Four rungs, one contract: R0 (rules,
always available, the control arm), v0 (zero-shot letter readout from the
routed SLM),
v1 (journal-LoRA), v2 (embedding recall). A rung differs only in who fills
``scores``; the engine owns recall, render, the event, and the router.

No module-scope MLX import — the model path is a subprocess in the model
venv (or ``AE_REC_SERVER`` HTTP), so CI (ubuntu+windows, no macOS) stays
green with the no-model R0 tests.

Contract highlights (the review-round fixes):
- 25 candidates + ``none`` = 26 options (the decision kernel hard-caps a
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
import re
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

RENDER_VER = 2                 # round-28: the criterion scrubs machine
                               # paths (68/200 sim events' criterion
                               # quoted /Users/... inside asset
                               # descriptions — render is TRAINING
                               # INPUT); old renders carry render_ver 1
                               # and the router re-renders them
PROFILE_VER = 1
READOUT_VER = 1                # the probability space's version — A2 (the
                               # 26-id softmax) redefines p_max/none_p and
                               # bumps it; calibration curves
                               # stratify on it
MAX_CANDIDATES = 25            # + none = 26 = the kernel's cap
LETTERS = string.ascii_uppercase
NONE_LETTER = "Z"
CONTROL_EPS = 0.1              # ε-coin: share of routed calls R0 controls
COVERAGE_MOMENTS = 12          # journal moments the doctor probe replays
COVERAGE_CAP = 25              # candidate cap of the probe's replay
EXPORT_SESSION_CAP = 20        # training samples kept per session (hygiene)
QUOTA = {"fts": 8, "like": 8, "vec": MAX_CANDIDATES, "profile": 6,
         "reuse": 2}
                               # R0b per-path quotas (books 03/§3 R0b) — one
                               # recall path cannot crowd the union; first-
                               # path-wins attribution (review B-7). The vec
                               # tier's quota IS its cap: vec_k seats the
                               # tier at search time (<= MAX_CANDIDATES), so
                               # R0b never re-sinks a semantic member
INTERLEAVE_ENV = "AE_REC_INTERLEAVE"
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
    decision model. None when nothing is installed."""
    env = os.environ.get("AE_MODEL_DIR")
    if env:
        return env if os.path.isdir(env) else None
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    local = os.path.join(repo, MODEL_SUBDIR)
    if os.path.isdir(local):
        return local
    return DEFAULT_MODEL_DIR if os.path.isdir(DEFAULT_MODEL_DIR) else None


def model_source() -> str | None:
    """Where the model dir came from — the DEFAULT_* fallbacks are
    machine paths, and `ae model` must say which is in play."""
    if os.environ.get("AE_MODEL_DIR"):
        return "env AE_MODEL_DIR"
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.isdir(os.path.join(repo, MODEL_SUBDIR)):
        return f"repo {MODEL_SUBDIR}"
    if os.path.isdir(DEFAULT_MODEL_DIR):
        return "default (machine path)"
    return None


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
    """The router's counters in ONE pass — resolved/superseded/miss, per-model
    served counts, shadow-shared decisions, the v1 render-version gate and
    the per-project accepted counts (route() used to re-scan every
    event on every call). Memoized on a fingerprint that includes the
    session STATE — a close is an UPDATE on `sessions`, so the old key
    (max event_id, session count) missed it and a long-lived MCP process
    kept routing on stale counters ."""
    try:
        max_e = conn.execute("SELECT COALESCE(MAX(event_id),0) FROM asset_events").fetchone()[0]
        n_s, n_open, max_closed = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(status='open'),0), "
            "COALESCE(MAX(closed_at),'') FROM sessions").fetchone()
        key = (conn.execute("PRAGMA database_list").fetchone()[2],
               max_e, n_s, n_open, max_closed)
    except Exception:
        key = None
    if key is not None and _COUNT_CACHE.get("key") == key:
        return _COUNT_CACHE["val"]
    events = _recommend_events(conn)
    proj_of = {r[0]: r[1] for r in conn.execute(
        "SELECT session_id, project FROM sessions")}
    res = {"total": len(events), "accepted": 0, "miss": 0, "superseded": 0,
           "by_model": Counter(), "shared": 0, "resolved": 0,
           "by_project_accepted": {}, "v1_render_ok": True}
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
        # the v1 render-version gate, folded into the same pass 
        if (d.get("model") or "").startswith("v1") \
                and d.get("render_ver") != RENDER_VER:
            res["v1_render_ok"] = False
        if st["status"] == "accepted":
            p = proj_of.get(e["session_id"])
            if p:
                res["by_project_accepted"][p] = \
                    res["by_project_accepted"].get(p, 0) + 1
    val = {"total": res["total"], "accepted": res["accepted"],
           "miss": res["miss"], "superseded": res["superseded"],
           "resolved": res["resolved"], "shared": res["shared"],
           "by_model": dict(res["by_model"]),
           "by_project_accepted": res["by_project_accepted"],
           "v1_render_ok": res["v1_render_ok"]}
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
    cold-start promotion signal. Reads the memoized single pass ."""
    if not project:
        return 0
    return recommend_counts(conn)["by_project_accepted"].get(project, 0)


def route(conn, project: str | None = None, model: str = "auto") -> dict:
    """(model_id, reason) + the counters that decided it. Deterministic —
    every input is a journal counter or a filesystem fact."""
    counts = recommend_counts(conn)
    installed = model_installed()
    cfg = model_config() or {}
    render_ver_ok = counts["v1_render_ok"]
    base = {"counts": {k: v for k, v in counts.items()
                       if k not in ("by_model", "by_project_accepted")},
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
        # hygiene: a note whose purpose was INHERITED from the session
        # is not a decision moment — it never enters the trail
        if d.get("purpose_inherited"):
            continue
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
    for FTS rows (score_parts set), NULL score for the LIKE tier — which
    carries `like` in `why` — and None for the rest. Three regimes, not a
    sum, so R0 fuses by rank. The old `score is not None` test never
    fired (LIKE rows carry no score), so LIKE-only queries degenerated the
    R0 control vector to all-zeros."""
    fts: dict[int, int] = {}
    like: dict[int, int] = {}
    for i, r in enumerate(rows):
        aid = r["asset_id"]
        if r.get("score_parts") is not None:
            fts[aid] = i
        elif "like" in (r.get("why") or []):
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


def tier_membership(rows: list[dict], query: str | None, profile: dict,
                    reuse: dict) -> dict[int, str]:
    """FIRST-PATH-WINS attribution (review B-7): a row can sit in several
    tiers (one row is both an FTS hit and a tag-affinity hit), but the
    per-path quota must attribute each row exactly once. Priority
    fts > vec > like > profile > reuse — the same predicates r0_scores
    uses, so attribution and scoring never disagree. The vec tier sits
    above like because a union member CAN carry `like` in why (it also
    matches lexically) — but the recall path that seated it is the vec
    tier, and the dedup guarantees a vec member is never also an FTS
    page row (score_parts never rides a vec row)."""
    tiers = _tier_ranks(rows)
    q_terms = {t.lower() for t in (query or "").split()}
    prof_tags = {t for t, _ in (profile.get("tags") or [])}
    seats = set(reuse.get("taken") or {})
    out: dict[int, str] = {}
    for r in rows:
        aid = r["asset_id"]
        if aid in tiers["fts"]:
            out[aid] = "fts"
            continue
        if r.get("vec_cos") is not None:
            out[aid] = "vec"
            continue
        if aid in tiers["like"]:
            out[aid] = "like"
            continue
        tags = {t.lower() for t in (r.get("tags") or [])}
        if (q_terms and (tags & q_terms)) or (prof_tags and (tags & prof_tags)):
            out[aid] = "profile"
            continue
        if aid in seats:
            out[aid] = "reuse"
    return out


def apply_quota(order: list[int], r0: list[float], rows: list[dict],
                member: dict[int, str]) -> tuple[list[int], dict]:
    """R0b quotas with sink demotion (books 03/§3 R0b, review B-7): walk
    the score-sorted order, attribute each row to its first path, and sink
    a row whose tier is full to the tail (below every unfull tier's rows).
    Deterministic — the order arrives score-sorted with the row index as
    tiebreak, and both piles keep their relative order. Returns the new
    order and `path_mix` (seated rows per tier — the event's audit field:
    which quotas were actually used)."""
    counts = {t: 0 for t in QUOTA}
    kept: list[int] = []
    sunk: list[int] = []
    for i in order:
        t = member.get(rows[i]["asset_id"])
        if t is None or counts[t] < QUOTA[t]:
            if t:
                counts[t] += 1
            kept.append(i)
        else:
            sunk.append(i)
    return kept + sunk, counts


def _interleave(a: list[int], b: list[int]) -> list[int]:
    """Team-draft interleaving: alternate the two rankings' heads,
    skipping repeats. The served order the interleaving experiment scores
    (the ε-coin stays OFF while it runs: two control mechanisms must
    not split the same moments four ways)."""
    out: list[int] = []
    seen: set[int] = set()
    i = j = 0
    while i < len(a) or j < len(b):
        # the pointer ALWAYS advances — a repeat only skips the append
        # (a skip-without-advance would spin forever on duplicates)
        if i < len(a):
            if a[i] not in seen:
                out.append(a[i])
                seen.add(a[i])
            i += 1
        if j < len(b):
            if b[j] not in seen:
                out.append(b[j])
                seen.add(b[j])
            j += 1
    return out


# ------------------------------------------------------------------ render

_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def _sanitize(text: str) -> str:
    """The trust boundary (review §4.5): candidate rows carry CORPUS text
    (paths, tags, descriptions, bodies) into the prompt and into the
    agent's terminal. Control characters die, whitespace collapses, and a
    fragment that opens like a state block ([QUERY] / [PROFILE] / …) is
    printed as data, not structure."""
    t = _CTRL.sub(" ", text or "")
    t = " ".join(t.split())
    t = re.sub(r"^[\[(](profile|query|filters|excluded|recent)\b[\])]\s*",
               "", t, flags=re.I)
    return t


_ABS_PATH = re.compile(r"(?<![\w.])/(?:Users|Volumes|home|root)/\S*")


def _scrub_paths(text: str) -> str:
    """The machine-path scrub (round-28 review §3.4): asset descriptions
    quote absolute paths (the corpus was harvested under /Users/...),
    and the criterion rides into the render — which is TRAINING INPUT,
    so machine paths were training data. The journal-hygiene counter
    found 68/200 sim events carrying one; <abs> replaces the whole path
    token. Coarse by design — a path is never content."""
    return _ABS_PATH.sub("<abs>", text or "")


def _row_text(r: dict, desc: str | None, root_dir: str | None) -> str:
    """One candidate line — the sheet label's discipline: id, kind, dims,
    license, root/dir, ≤6 tags, desc ≤60 chars. Missing fields print '-'."""
    parts = [str(r["asset_id"]), _sanitize(r.get("kind") or "-")]
    w, h = r.get("width"), r.get("height")
    parts.append(f"{w}×{h}" if w and h else "-")
    parts.append(_sanitize(r.get("license") or "no-license"))
    parts.append(_sanitize(root_dir or "-"))
    tags = [_sanitize(t) for t in (r.get("tags") or [])[:6] if _sanitize(t)]
    parts.append(",".join(tags) if tags else "-")
    if desc:
        d = _sanitize(desc)
        d = d if len(d) <= 60 else d[:59] + "…"
        parts.append(d)
    return _scrub_paths("  ".join(parts))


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
    lines.append(f"[QUERY]   {_sanitize(query) if query else '(none)'}")
    fparts = [f"{k}={_sanitize(str(v))}" for k, v in (filters or {}).items()
              if v not in (None, False, [], {}) and k not in ("query", "limit")]
    if fparts:
        lines.append("[FILTERS] " + "  ".join(fparts))
    if excluded_free:
        lines.append("[EXCLUDED] " + ", ".join(_sanitize(x)
                                               for x in excluded_free))
    return "\n".join(lines)


def build_row(conn, rows: list[dict], query: str | None, profile: dict,
              filters: dict | None, excluded_free: list[str] | None,
              seed: int) -> tuple[dict, list[dict], list[int]]:
    """The kernel row + the rendered order + the shuffle permutation.
    Candidates are seeded-shuffled before letters are assigned
    (position-bias control, book ch07); the engine maps letters back
    through `cand_order`, and the model-reorder path maps option positions
    back through `order` (options[i] is rows[order[i]], not rows[i])."""
    if len(rows) > MAX_CANDIDATES:
        raise ValueError(
            f"recommend: {len(rows)} candidates exceed the kernel cap "
            f"({MAX_CANDIDATES} + none)")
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


def letter_ids_hash() -> str | None:
    """The readout's identity: hash of the model's pinned
    letter token ids, or of the engine's A-Z+Z alphabet when no model ran.
    Paired reproduction and calibration curves need this — the same
    letters must mean the same probabilities across events."""
    ids = (model_config() or {}).get("letter_token_ids")
    raw = json.dumps(ids if ids else LETTERS + NONE_LETTER)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def model_temp() -> float | None:
    """The kernel's `choice` temperature from decision_config — recorded
    with the event so a calibration curve knows which generation settings
    produced the probabilities (review §4.3)."""
    cfg = model_config() or {}
    t = (cfg.get("temperature_by_type") or {}).get("choice")
    return t if isinstance(t, (int, float)) else None


def kernel_ver() -> str | None:
    """The render kernel's identity: sha256 over the kernel package's
    .py files. The event stores the structured row + its hash — the
    PROMPT itself is rendered inside the kernel — so a kernel upgrade
    that changes the template is visible at the event level instead of
    silently diverging training prompts from served ones."""
    kd = kernel_dir()
    if not kd:
        return None
    pkg = os.path.join(kd, "startlux_decision")
    if not os.path.isdir(pkg):
        return None
    h = hashlib.sha256()
    for fn in sorted(os.listdir(pkg)):
        if fn.endswith(".py"):
            try:
                with open(os.path.join(pkg, fn), "rb") as f:
                    h.update(fn.encode())
                    h.update(f.read())
            except OSError:
                continue
    return h.hexdigest()[:16]


# The canonical input prompt_template_hash renders once — template
# identity in bytes, independent of any one moment's row
_CANON_STATE = "asset-engine template probe"
_CANON_SPEC = {"type": "choice", "instructions": "Pick one.",
               "criteria": {"0": "alpha", "1": "beta"}}
_PT_CACHE: dict = {}


def prompt_template_hash() -> str | None:
    """sha of the CANONICAL prompt the kernel renders. The kernel
    renders prompts internally (jevfmt) and the event stores the row,
    so this hash — <render version>:<sha of the canonical messages> —
    is what ties the training prompt to the served one; letter-token
    training is prompt-format sensitive, and the export manifest
    carries it. jevfmt is dependency-free, so it imports
    straight from the kernel tree. None when no kernel dir."""
    kd = kernel_dir()
    if kd in _PT_CACHE:
        return _PT_CACHE[kd]
    out = None
    if kd:
        try:
            import importlib.util
            path = os.path.join(kd, "startlux_decision", "jevfmt.py")
            spec = importlib.util.spec_from_file_location("_ae_jevfmt",
                                                          path)
            mod = importlib.util.module_from_spec(spec)
            # compile the SOURCE, not the possibly-stale __pycache__
            # — the hash claims the template's bytes
            with open(path, encoding="utf-8") as f:
                exec(compile(f.read(), path, "exec"), mod.__dict__)
            rec = mod.from_systemone(_CANON_STATE, _CANON_SPEC)
            msgs, _order = mod.messages(rec)
            out = (f"{mod.VERSION}:"
                   f"{mod.short_hash(json.dumps(msgs, ensure_ascii=False))}")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            out = None
    _PT_CACHE[kd] = out
    return out


# ------------------------------------------------------------------ excludes

def parse_excludes(exclude: list[str] | str | None) -> tuple[dict, list[str]]:
    """`--exclude orient=square --exclude tag:nocturne --exclude subject:x
    --exclude 水印版` → (structured filters the engine enforces, free text
    for the prompt). The grammar exists because free text cannot be a hard
    filter: the tags table has no watermark row, so 水印版 would die in the
    prompt while the user believes it is enforced. `tag:X`/`subject:X`
    go to `tag_not` — the exclusion entry point, where the old `tags`
    routing demanded the asset HAVE the tag (the exact inverse)."""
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
        if low.startswith("tag:"):
            struct.setdefault("tag_not", []).append(ex[4:])
        elif low.startswith("subject:"):
            # kept as ns:name — search's tag_frag splits it (and the
            # alias join runs on both forms)
            struct.setdefault("tag_not", []).append(ex)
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
                     tokens: int | None = None, arm: str = "treatment",
                     coin: float | None = None, p_max: float | None = None,
                     chance_corrected: float | None = None,
                     n_options: int | None = None,
                     attach_warning: str | None = None,
                     path_mix: dict | None = None,
                     interleave: bool = False,
                     coin_live: bool = True) -> int | None:
    """The keystone event. asset_id NULL, purpose_note = the query (the
    resolution join), the full row stored (drift fix), R0's vector always
    (control arm). THE EVENT CONTRACT (frozen — review §4.4):
    scores and scores_r0 are both in OPTIONS space (`scores_index`);
    arm/coin record the ε-coin control draw; p_max/chance_corrected/
    n_options the confidence context; readout_ver + letter_ids_hash +
    model_temp the probability space's identity (calibration stratifies
    on readout_ver); path_mix the seated rows per recall tier
    (B-7); experiment the coin/interleave phasing. Returns
    event_id, or None with no session."""
    if sess is None:
        return None
    detail = {
        "query": query, "filters": filters or {}, "k": k,
        "candidates": cand_ids, "cand_order": cand_order, "seed": seed,
        "scores": scores, "scores_r0": scores_r0,
        "scores_index": "options",
        "arm": arm, "coin": coin,
        "p_max": p_max, "chance_corrected": chance_corrected,
        "n_options": n_options,
        "excluded": excluded, "profile_src": profile_src,
        "project_events_at_call": project_events(
            conn, (sess["project"] if isinstance(sess, dict)
                   else sess["project"])),
        "render_ver": RENDER_VER, "profile_ver": PROFILE_VER,
        "readout_ver": READOUT_VER,
        "letter_ids_hash": letter_ids_hash(), "model_temp": model_temp(),
        "kernel_ver": kernel_ver(),
        "prompt_template_hash": prompt_template_hash(),
        "path_mix": path_mix or {},
        "experiment": {"coin": CONTROL_EPS if coin_live else 0.0,
                       "interleave": bool(interleave)},
        "model": model, "route_reason": reason,
        "render": row, "render_hash": render_hash(row),
    }
    if tokens is not None:
        detail["tokens"] = tokens
    if explore:
        detail["explore"] = explore
    if attach_warning:
        detail["attach_warning"] = attach_warning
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
    persistent model server) when set, else a one-shot subprocess in the
    model venv. Returns {pick, confidence, probabilities, ms} or None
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
    parsed = _parse_model_answer(out)
    if parsed is None:
        return None
    parsed["ms"] = round((time.monotonic() - t0) * 1000, 1)
    return parsed


def _parse_model_answer(out: dict) -> dict | None:
    """Everything model_score does AFTER the transport: answer extraction,
    probability mapping, token accounting. Split out so CI can feed a
    recorded answers/usage JSON through the mapping with no
    macOS and no weights (review §4.10)."""
    ans = (out.get("answers") or {}).get("pick") or {}
    probs = ans.get("probabilities") or {}
    if not probs:
        return None
    usage = out.get("usage") or {}
    return {"pick": ans.get("choice"),
            "confidence": ans.get("confidence"),
            "probabilities": probs,
            "tokens": usage.get("input_tokens")}


# ------------------------------------------------------------------ the surface

def recommend(conn, query: str | None, *, k: int = MAX_CANDIDATES,
              model: str = "auto", session=None, project: str | None = None,
              filters: dict | None = None,
              exclude: list[str] | str | None = None,
              explore: int = 0, seed: int | None = None,
              overfetch: int = 50, include_superseded: bool = False,
              interleave: bool | None = None) -> dict:
    """The one call surface. Recall (search) → R0 (with per-path quotas)
    → render → model (when routed) → event (when a session is open) →
    response. `include_superseded` lifts the lifecycle hard exclusion (B-6:
    a purpose naming a version WANTS the superseded render).
    `interleave` (or $AE_REC_INTERLEAVE) runs the team-draft experiment
    and turns the ε-coin off for the call."""
    t0 = time.monotonic()
    k = max(1, min(k, MAX_CANDIDATES))   # The cap is a contract
    # session: explicit ref → strict resolve-or-open; None → resolve (the
    # event needs an open session, the ranking does not)
    explicit = session is not None
    if session is not None:
        sess = session_mod.resolve_or_open(conn, session)
    else:
        sess = session_mod.resolve(conn)
    if project is None:
        project = (sess["project"] if sess is not None else None) or os.getcwd()
    # An implicit attach takes the NEWEST open session whatever its
    # project — the event would become another project's training sample.
    # Warn when the attach crosses projects; --session overrides.
    attach_warning = None
    if sess is not None and not explicit and project:
        sp = sess["project"] or ""
        cwd = os.getcwd()
        if sp and not (cwd == sp or cwd.startswith(sp.rstrip("/") + "/")
                       or sp.startswith(cwd)):
            attach_warning = (
                f"attached to open session {sess['session_uid']} of project "
                f"{sp} — cwd is {cwd}; pass --session if that is not your "
                "project")
    filters = dict(filters or {})
    struct, free = parse_excludes(exclude)
    for key, val in struct.items():
        if key == "tag_not":
            filters["tag_not"] = list(filters.get("tag_not") or []) + val
        else:
            filters.setdefault(key, val)
    if seed is None:
        seed = int.from_bytes(os.urandom(4), "big")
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
    # B-6: superseded renders are out of the union unless the purpose
    # names a version (optimize's verdict survives rescan — `superseded ∧
    # status='ok'` — but a candidate list is not an audit trail)
    if not include_superseded:
        rows = [r for r in rows if r.get("lifecycle") != "superseded"]
    r0 = r0_scores(conn, rows, query, profile, reuse)
    member = tier_membership(rows, query, profile, reuse)
    order = sorted(range(len(rows)), key=lambda i: (-r0[i], i))
    order, path_mix = apply_quota(order, r0, rows, member)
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
    row, cand_order, order = build_row(conn, rows, query, profile, filters,
                                       free, seed)
    cand_ids = [r["asset_id"] for r in rows]
    # BOTH vectors live in OPTIONS space — the stored render's
    # option order (25 shuffled letters + none). scores[i] is the model's
    # probability for options[i]; scores_r0[i] the R0 score of the asset
    # behind options[i] (0.0 in the none slot). One index space, one
    # contract — the old candidate-order r0 vector was a different space
    # and any win-rate code zipping the two would silently misread.
    r0_by_id = {r["asset_id"]: s for r, s in zip(rows, r0)}
    letter_to_id = {c["letter"]: c["asset_id"] for c in cand_order}
    scores_r0 = [0.0 if o["id"] == NONE_LETTER
                 else round(r0_by_id.get(letter_to_id.get(o["id"]), 0.0), 4)
                 for o in row["options"]]
    # route + model. `scores` = the challenger's probs whenever a model ran
    # (serving or shadowing); `scores_r0` is always the control vector —
    # the pair is what the router's win-rate reads.
    rt = route(conn, project=project, model=model)
    served_model = rt["model"]
    cold = rt["reason"].startswith("project-cold")
    # ε-coin control arm (review §4.3): on CONTROL_EPS of routed
    # calls R0 serves and the model scores in shadow — randomized with the
    # recorded seed, not "the first call of a session" (a systematically
    # different context: cold profile, no reuse history)
    coin = control_coin(seed)
    # Phasing: interleaving and the coin are mutually exclusive —
    # both manufacture control samples, and at ~2.5 moments/day two
    # mechanisms split them four ways
    interleave = ((os.environ.get(INTERLEAVE_ENV, "").lower()
                   in ("1", "true", "yes")) if interleave is None
                  else bool(interleave))
    coin_live = (model == "auto" and not cold and not interleave)
    control = (coin_live and served_model in ("v0", "v1")
               and coin < CONTROL_EPS)
    arm = "treatment"
    if cold or control:
        served_model = "r0"      # R0 serves; the model scores in shadow
        arm = "cold" if cold else "control"
    scores = None
    probs_by_letter: dict[str, float] = {}
    ms_tokens = None
    want_model = (served_model in ("v0", "v1") or model == "shadow"
                  or cold or control)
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
    # The confidence contract — p_max, the option count and the
    # chance-corrected confidence ride the event. The abstention gate stays
    # the raw none threshold until the dev-set calibration curve exists
    # (v0.5); the corrected value is what the gate will read then.
    n_options = len(row["options"])
    p_max = max(probs_by_letter.values()) if probs_by_letter else None
    chance_corrected = ((p_max - 1.0 / n_options) / (1.0 - 1.0 / n_options)
                        if p_max is not None and n_options > 1 else None)
    # served order: model probs descending when the model SERVES (cold
    # shadow keeps R0's order, flags none), else R0 order
    served = rows
    model_order: list[int] = []
    if probs_by_letter and served_model in ("v0", "v1"):
        keyed = []
        for i, o in enumerate(row["options"]):
            if o["id"] == NONE_LETTER:
                continue
            # option position i -> row index order[i] (the shuffle)
            keyed.append((probs_by_letter.get(o["id"], 0.0), order[i]))
        keyed.sort(key=lambda x: -x[0])
        model_order = [i for _, i in keyed]
        if interleave and model_order:
            # team-draft: R0's head and the model's head alternate — the
            # served order the experiment reads
            served = [rows[i] for i in _interleave(order, model_order)]
        else:
            served = [rows[i] for i in model_order]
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
        conn, sess, row, cand_ids, cand_order, scores, scores_r0,
        served_model, rt["reason"], query, filters,
        {"structured": struct, "free": free} if (struct or free) else None,
        profile.get("src", "empty"), seed, k, explore_ids or None,
        tokens=ms_tokens, arm=arm, coin=round(coin, 4), p_max=p_max,
        chance_corrected=chance_corrected, n_options=n_options,
        attach_warning=attach_warning, path_mix=path_mix,
        interleave=interleave, coin_live=coin_live)
    conn.commit()
    out = {
        "query": query, "model": served_model, "reason": rt["reason"],
        "k": k, "seed": seed, "render_ver": RENDER_VER,
        "profile_src": profile.get("src", "empty"),
        "project": project,
        "event_id": event_id,
        "none_probability": none_p,
        "p_max": round(p_max, 4) if p_max is not None else None,
        "chance_corrected": (round(chance_corrected, 4)
                             if chance_corrected is not None else None),
        # The RAW none threshold, not a trusted verdict — the
        # calibration curve (v0.5) turns this into the abstain gate
        "abstain_raw": bool(none_p is not None and none_p >= 0.5),
        "arm": arm, "path_mix": path_mix, "interleave": interleave,
        "tokens": ms_tokens,
        "rows": ranked,
        "hints": [],
        "ms": round((time.monotonic() - t0) * 1000, 1),
    }
    if event_id is None:
        out["hints"].append("no open session — ranking served, nothing "
                            "journaled (ae session open)")
    if attach_warning:
        out["hints"].append(attach_warning)
    if none_p is not None and none_p >= 0.5:
        out["hints"].append(
            f"model leans none ({none_p:.2f}, uncalibrated — abstain_raw, "
            "not a verdict) — verify the query covers the corpus first")
    if cold:
        out["hints"].append("cold project — R0 serves, v0 shadows; "
                            f"{rt.get('project_events', 0)} project events")
    elif control:
        out["hints"].append(f"ε-coin control (coin {coin:.3f} < "
                            f"{CONTROL_EPS}) — R0 served, the model scored "
                            "in shadow (arm=control)")
    elif scores is not None and served_model == "r0":
        out["hints"].append("shadow — v0 scored the same candidates "
                            "(paired decision recorded)")
    if interleave and model_order:
        out["hints"].append("interleave experiment — team-draft served "
                            "order, coin off for this call")
    return out


_SEARCH_FILTER_NAMES = {
    "kind", "category", "tags", "tag_ns", "tag_not", "license", "media",
    "hero", "curated", "publishable", "status", "lifecycle", "topic",
    "project", "root", "subtype", "exclude_kind", "orient", "min_width",
    "max_width", "min_height", "max_height", "rating_min", "era", "medium",
    # The query-shape flags — recommend's recall used to drop them
    # silently, and the coverage probe's best configuration
    # (--expand --any) was unreachable through the ladder
    "expand", "any_", "exact", "substring", "diverse_stem",
    "min_bytes", "max_bytes", "has_dims",
    # The vec tier (v2 recall) — the filters dict carries it so the
    # recommend EVENT records which calls used vector recall
    "vec_k", "vec_model",
}


def control_coin(seed: int) -> float:
    """The ε-coin draw for the control arm — a SEPARATE stream from the
    candidate shuffle (the shuffle seed must not decide the arm, and the
    arm's draw must not move the shuffle)."""
    return random.Random(seed ^ 0x5EEDC0).random()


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

_SEARCH_PARAM_DEFAULTS = {"diverse_threshold": 5}


def _visible_filters(filters: dict | None) -> dict:
    """The user-visible filter surface of a browse/search event (review
    ): drop empties and the internal defaults (diverse_threshold) —
    one hygiene rule for every event that carries filters."""
    return {k: v for k, v in (filters or {}).items()
            if v not in (None, False, [], {}, 0)
            and v != _SEARCH_PARAM_DEFAULTS.get(k)}


def record_search_event(conn, query: str | None, filters: dict | None,
                        top_ids: list[int], session=None) -> int | None:
    """§1.5 — on from day 0: a `note` event (op='search') when a session is
    open, top-10 ids, deduped against an identical (query, filters) already
    recorded in the session. Only USER-VISIBLE filters ride the
    event (an internal default like diverse_threshold=5 is noise), and the
    dedupe scans the WHOLE session (search events are few; the old
    20-event window let a repeated query re-record)."""
    sess = session_mod.resolve(conn, session)
    if sess is None or not query:
        return None
    filt = _visible_filters(filters)
    detail = {"query": query, "filters": filt, "top_ids": top_ids[:10]}
    # dedupe: identical (query, filters) within the session
    for r in conn.execute(
            """SELECT detail FROM asset_events
                WHERE session_id=? AND kind='note' AND op='search'
                ORDER BY event_id DESC""", (sess["session_id"],)):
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


def record_view_event(conn, op: str, detail: dict, session=None) -> int | None:
    """The browse layer (review §4.1): `ae sheet` (op='sheet') and
    `ae preview` (op='preview') record what the agent LOOKED at, not only
    what it took — the coverage probe's root cause was that assets were
    chosen from contact sheets and the journal could not see browsing,
    the largest positive-sample source still unobservable. Sheet events
    dedupe like search events (same query+filters within the session);
    preview records every look. `ae scan` rides op='scan' (review §4.7:
    a session-level note, never a deposit event — resolution stays
    extract-only) and is SKIPPED when nothing changed (a nightly cron
    must not fill the journal with no-op notes). Hygiene:
    the same filter sanitization as search events, sheet `out` stores the
    basename, preview stores the root-relative segment instead of the
    absolute path, scan stores root NAMES."""
    sess = session_mod.resolve(conn, session)
    if sess is None:
        return None
    detail = dict(detail or {})
    if op == "sheet":
        detail["filters"] = _visible_filters(detail.get("filters"))
        if detail.get("out"):
            detail["out"] = os.path.basename(detail["out"])
        q = detail.get("query")
        filt = detail.get("filters")
        for r in conn.execute(
                """SELECT detail FROM asset_events
                    WHERE session_id=? AND kind='note' AND op='sheet'
                    ORDER BY event_id DESC""", (sess["session_id"],)):
            try:
                d = json.loads(r["detail"] or "{}")
            except (ValueError, TypeError):
                continue
            if d.get("query") == q and (d.get("filters") or {}) == filt:
                return None
    elif op == "preview":
        # the absolute path is machine-local; the root-relative segment
        # plus the asset_id carry the same signal
        aid = detail.get("asset_id")
        if aid is not None and detail.pop("path", None) is not None:
            rel = (_root_dirs_for(conn, [aid]) or {}).get(aid)
            if rel:
                detail["rel"] = rel
        if detail.get("path"):
            detail["path"] = os.path.basename(detail["path"])
    elif op == "scan":
        # Write only when the library CHANGED. new/updated are
        # deltas; `missing` is STATE (a persistent dangling count
        # re-counts every run and would disable the guard forever), so
        # only its INCREASE over the previous scan note counts
        prev_missing = None
        r = conn.execute(
            """SELECT detail FROM asset_events WHERE kind='note'
                  AND op='scan' ORDER BY event_id DESC LIMIT 1""").fetchone()
        if r is not None:
            try:
                prev_missing = json.loads(r["detail"] or "{}").get("missing")
            except (ValueError, TypeError):
                prev_missing = None
        missing = int(detail.get("missing") or 0)
        delta = (missing - int(prev_missing) if prev_missing is not None
                 else missing)
        changed = (int(detail.get("new") or 0) + int(detail.get("updated") or 0)
                   + max(0, delta))
        if not changed:
            return None          # a no-op rescan writes nothing
        detail["roots"] = [_root_name_for(conn, p)
                           for p in (detail.get("roots") or [])]
    eid = session_mod.record_event(
        conn, "note", op=op, asset_id=None, detail=detail,
        purpose_note=detail.get("query"), session=sess, implicit=False)
    if eid is not None:
        conn.commit()
    return eid


def _root_name_for(conn, path: str | None) -> str | None:
    """The registered root NAME for a path (the journal stores identities,
    not machine-local directories."""
    if not path:
        return None
    r = conn.execute(
        "SELECT name FROM roots WHERE path=? OR ? LIKE path || '/%'",
        (path, path.rstrip("/"))).fetchone()
    return r["name"] if r else os.path.basename(path.rstrip("/")) or path


def journal_moments(conn, project: str | None = None,
                    limit: int | None = None,
                    include_synthetic: bool = False) -> dict:
    """The moment enumeration — ONE rule for the probe, the export and the
    benchmark repo (review Q3): a session with recommend events yields one
    moment PER recommend event (key = the event_id; the accepted set is
    the window resolution; the SLATE is the stored candidate list); a
    session without yields (session, purpose) groups over extract/deposit
    events whose purpose was STATED — `purpose_inherited` events do not
    create a moment (an inherited purpose is the session's, not a
    decision's). Test sessions and cross-project attaches are excluded
    (a verification session was 7% of the denominator). Returns
    {"moments": [...], "excluded_test": n}."""
    sess_sql = "SELECT session_id, project, meta FROM sessions"
    args: list = []
    if project:
        sess_sql += " WHERE project=?"
        args.append(project)
    sess_sql += " ORDER BY session_id"
    moments: list[dict] = []
    excluded_test = 0
    excluded_synthetic = 0
    by_sess: dict[int, list] = {}
    for e in _recommend_events(conn):
        by_sess.setdefault(e["session_id"], []).append(e)
    for s in conn.execute(sess_sql, args):
        meta = {}
        try:
            meta = json.loads(s["meta"] or "{}")
        except (ValueError, TypeError):
            pass
        if meta.get("test"):
            excluded_test += 1
            continue
        if meta.get("synthetic") and not include_synthetic:
            # the simulator's virtual user never enters the gate, the
            # dev/holdout split, or the promotion count — the sim lives
            # in its own db; this is the belt when one leaks. The flag
            # is the SIM's own backtest reading its own journal — the
            # real gate always excludes
            excluded_synthetic += 1
            continue
        recs = by_sess.get(s["session_id"]) or []
        if recs:
            for e in recs:
                d = e.get("detail") or {}
                if d.get("attach_warning"):
                    continue        # a cross-project attach is not this
                                    # project's decision
                st = resolve_recommend(conn, e)
                moments.append({
                    "key": f"rec-{e['event_id']}", "source": "recommend",
                    "session_id": s["session_id"], "project": s["project"],
                    "purpose": e.get("purpose_note") or "",
                    "taken": st["accepted"],
                    "slate": sorted(d.get("candidates") or [])})
            continue
        # extract-only session: stated purposes group into moments
        groups: dict[str, list[int]] = {}
        order: list[str] = []
        for r in conn.execute(
                """SELECT asset_id, purpose_note, detail FROM asset_events
                    WHERE session_id=? AND kind IN ('extract','deposit')
                      AND asset_id IS NOT NULL AND purpose_note IS NOT NULL
                    ORDER BY event_id""", (s["session_id"],)):
            try:
                d = json.loads(r["detail"] or "{}")
            except (ValueError, TypeError):
                d = {}
            if d.get("purpose_inherited"):
                continue            # the session's purpose, not a moment
            if r["purpose_note"] not in groups:
                groups[r["purpose_note"]] = []
                order.append(r["purpose_note"])
            if r["asset_id"] not in groups[r["purpose_note"]]:
                groups[r["purpose_note"]].append(r["asset_id"])
        for purpose in order:
            moments.append({
                "key": f"ext-{s['session_id']}-{purpose[:24]}",
                "source": "extract", "session_id": s["session_id"],
                "project": s["project"], "purpose": purpose,
                "taken": groups[purpose], "slate": None})
    if limit and len(moments) > limit:
        moments = moments[-limit:]
    return {"moments": moments, "excluded_test": excluded_test,
            "excluded_synthetic": excluded_synthetic}


def coverage_probe(conn, project: str | None = None,
                   limit_moments: int = COVERAGE_MOMENTS,
                   flags: dict | None = None, cap: int = COVERAGE_CAP) -> dict:
    """The recall-first gate, replayed READ-ONLY (design §6.6; the doctor
    staple and the benchmark repo's regression), on journal_moments — the
    REAL purposes are the probe (synthetic queries may tune the recall
    side but never enter the gate). TWO numbers:
    coverage_recall — a fresh top-`cap` replay, the improvable lower bound
    v2 targets; coverage_slate — the assets the ladder ACTUALLY rendered
    (the frozen candidate list of each recommend moment), the reranker's
    historical ceiling. No events are written."""
    if flags is None:
        flags = {"expand": True, "any_": True}
    jm = journal_moments(conn, project=project, limit=limit_moments)
    moments = jm["moments"]
    total = covered = zero = 0
    slate_total = slate_covered = 0
    per_moment = []
    for m in moments:
        taken = set(m["taken"])
        try:
            rows = search_mod.search(conn, query=m["purpose"],
                                     limit=cap, **flags)
        except Exception:
            rows = []
        ids = {r["asset_id"] for r in rows}
        c = len(taken & ids)
        total += len(taken)
        covered += c
        if c == 0:
            zero += 1
        entry = {"key": m["key"], "session_id": m["session_id"],
                 "purpose": (m["purpose"] or "")[:60],
                 "taken": len(taken), "covered": c}
        if m["slate"] is not None:
            sc = len(taken & set(m["slate"]))
            slate_total += len(taken)
            slate_covered += sc
            entry["slate_covered"] = sc
        per_moment.append(entry)
    return {"moments": len(moments), "acceptances": total,
            "covered": covered,
            "coverage_pct": (round(100.0 * covered / total, 1)
                             if total else None),
            "coverage_recall_pct": (round(100.0 * covered / total, 1)
                                    if total else None),
            "coverage_slate_pct": (round(100.0 * slate_covered / slate_total,
                                         1) if slate_total else None),
            "slate_moments": sum(1 for m in moments
                                 if m["slate"] is not None),
            "zero_moments": zero, "flags": flags, "cap": cap,
            "excluded_test_sessions": jm["excluded_test"],
            "excluded_synthetic_sessions": jm["excluded_synthetic"],
            "per_moment": per_moment}


# ------------------------------------------------------------------ export

def export_for_train(conn, out_path: str | None = None,
                     project: str | None = None, since: str | None = None,
                     fmt: str = "jsonl", include_unresolved: bool = False,
                     session_cap: int = EXPORT_SESSION_CAP,
                     include_synthetic: bool = False) -> dict:
    """§1.6 — the training-data builder. Per recommend event: the STORED
    render (never re-rendered), the soft target distribution over accepted
    letters, negatives, and the control-arm R0 vector. Hygiene:
    TRAINING samples by default — `accepted` only (a superseded/miss/pending
    window has an all-zero target; miss and superseded ride
    --include-unresolved for eval/audit), the most recent `session_cap`
    per session, and inherited-purpose notes never entered the profile's
    trail in the first place. 10–20% dev split is the trainer's job
    (temporal holdout); this emits the pool."""
    scans = resolution_scan(conn, project=project)
    by_eid = {x["event_id"]: x for x in _recommend_events(conn)}
    # Test sessions are verification scaffolding, not training data;
    # synthetic sessions are the simulator's virtual user — neither
    # enters the pool, the gate, or the dev/holdout split
    test_sess = set()
    n_synth_excluded = 0
    for r in conn.execute("SELECT session_id, meta FROM sessions"):
        try:
            meta = json.loads(r["meta"] or "{}") or {}
            if meta.get("test"):
                test_sess.add(r["session_id"])
            elif meta.get("synthetic"):
                # the sim's OWN db exports its own virtual users — the
                # flag is the training-data side of journal_moments'
                # include_synthetic; the REAL library never passes it
                n_synth_excluded += 1
                if not include_synthetic:
                    test_sess.add(r["session_id"])
        except (ValueError, TypeError):
            pass
    # the per-session cap keeps the most RECENT samples (scans are
    # event-ordered, so the tail of each session's list is the newest)
    by_sess: dict = {}
    for st in scans:
        if st["session_id"] in test_sess:
            continue
        by_sess.setdefault(st["session_id"], []).append(st["event_id"])
    # ids[-0:] is the WHOLE list in Python — cap<=0 means "keep none"
    cap_ok = ({eid for ids in by_sess.values() for eid in ids[-session_cap:]}
              if session_cap > 0 else set())
    dropped_by_cap = sorted(
        eid for ids in by_sess.values() for eid in ids
        if eid not in cap_ok)
    lines = []
    n_acc = n_miss = n_sup = n_skip = 0
    for st in scans:
        e = by_eid[st["event_id"]]
        if st["session_id"] in test_sess:
            continue
        if since and (e["created_at"] or "") < since:
            continue
        if st["event_id"] not in cap_ok:
            continue
        if st["status"] != "accepted" and not include_unresolved:
            n_skip += 1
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
            "readout_ver": d.get("readout_ver"),
            "kernel_ver": d.get("kernel_ver"),
            "prompt_template_hash": d.get("prompt_template_hash"),
            "experiment": d.get("experiment"),
            "state": (d.get("render") or {}).get("state"),
            "instructions": (d.get("render") or {}).get("instructions"),
            "options": (d.get("render") or {}).get("options"),
            "cand_order": d.get("cand_order"),
            "candidates": d.get("candidates"),
            "target": target, "target_letters": accepted_letters,
            "negatives": [id_to_letter[a] for a in st["negatives"]
                          if a in id_to_letter],
            "scores_r0": d.get("scores_r0"),
            "scores_index": d.get("scores_index", "options"),
            "arm": d.get("arm"),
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
                   # the trainer's key (finetune_lora reads "targets");
                   # the singular stays as the audit copy
                   "targets": {"pick": rec["target"]},
                   "meta": {k: rec[k] for k in
                           ("event_id", "session_id", "query", "model",
                            "render_ver", "render_hash", "readout_ver",
                            "kernel_ver", "prompt_template_hash",
                            "experiment", "status",
                            "cand_order", "candidates", "scores_r0",
                            "scores_index", "arm", "excluded",
                            "profile_src", "created_at")}}
        lines.append(json.dumps(rec, ensure_ascii=False))
    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + ("\n" if lines else ""))
    return {"events": len(lines), "accepted": n_acc, "miss": n_miss,
            "superseded": n_sup, "skipped_unresolved": n_skip,
            # A silent truncation is unauditable — the cap's
            # victims ride the report (E1: manifest + rejected reasons)
            "dropped_by_cap": {"count": len(dropped_by_cap),
                               "event_ids": dropped_by_cap},
            "test_sessions_excluded": len(test_sess),
            "synthetic_sessions_excluded": (
                0 if include_synthetic else n_synth_excluded),
            "out": out_path, "format": fmt,
            "scores_index": "options",
            "status_semantics": {
                "accepted": "≥1 candidate extracted in the window — "
                            "training sample (default export)",
                "miss": "window closed, none taken — eval only",
                "superseded": "a later recommend replaced the window — "
                              "eval only",
                "pending": "window still open — eval only"},
            "lines": lines if not out_path else None}


# ------------------------------------------------------------------ retention

def purge_journal(conn, before: str, project: str | None = None,
                  dry_run: bool = False) -> dict:
    """The retention policy (review §4.1): delete EVENTS older than
    `before` (created_at is ISO — the string comparison is exact), scoped
    to one project when given. Sessions stay (the uid mapping is cheap
    and an empty session still anchors its assets); `--for-train` files
    are prompt copies and leave with the operator's rm (documented, not
    chased). `ae journal purge --before DATE [--project P] [--dry-run]`."""
    sql = "DELETE FROM asset_events WHERE created_at < ?"
    args: list = [before]
    if project:
        sql += (" AND session_id IN (SELECT session_id FROM sessions "
                "WHERE project=?)")
        args.append(project)
    if dry_run:
        n = conn.execute(sql.replace("DELETE FROM", "SELECT COUNT(*) FROM", 1),
                         args).fetchone()[0]
        return {"deleted": n, "before": before, "project": project,
                "dry_run": True}
    cur = conn.execute(sql, args)
    conn.commit()
    return {"deleted": cur.rowcount, "before": before,
            "project": project, "dry_run": False}