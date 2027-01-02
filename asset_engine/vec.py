"""Embedding recall — the v2 rung's infrastructure (design §3 v2).

The ``asset_vecs`` side table (schema v6): one fp16 vector per asset
per model — bge-m3 1024-dim is 2 KB/asset (~79 MB for 38k), and
brute-force cosine is ms-scale at this size, so no ANN index. Recall
is the QUOTA UNION inside ``search``: FTS/LIKE members keep their bm25
order, the vector tier contributes up to ``vec_k`` semantic members
(deduped, cosine order), and the union is capped by the page limit —
a reranker cannot fix recall, so the embedder feeds the same 25-slot
slate the lexical tiers fill.

The embedder is a SUBPROCESS in its own venv (the scorer pattern — no
module-scope torch import, CI stays ubuntu+windows without weights):
one JSON line in, one out per batch.

  in : {"texts": [[id, text], ...], "batch": 64, "max_len": 512,
        "prefix": <query instruction, embed side only>}
  out: {"vecs": [[id, b64_fp16], ...], "ms": ...}

The query side CAN carry the bge-m3 retrieval instruction (the
official asymmetric encoding — doc side bare, query side instructed);
the default is EMPTY because the A/B on the journal's 14 real purposes
showed bare queries recall ~1.5x better on catalog-style docs (the
instruction is tuned for passage retrieval, and these docs are short
path+tags+desc lines) — ``AE_VEC_QUERY_PREFIX`` opts the instruction
in. The doc text is ROOT-RELATIVE
(path under the root, root name prefixed) so the index is portable
across machines. Every row carries ``text_ver`` / ``embedder_rev`` /
``max_len``: a changed formula or weights under the same model label
is detected (``vec info`` / doctor ask for ``--rebuild``) instead of
silently mixing two vector generations. The weights dir must be local
— no HF-id fallback, and the worker runs with the hub offline.

Resolution (the scorer's env > repo > default shape):

- dir      ``AE_VEC_DIR`` > repo ``models/asset-vec`` >
           ``~/Documents/LLMs/bge-m3-embedder``
- model    ``AE_VEC_MODEL_PATH`` > ``<dir>/model`` > the HF id
           ``BAAI/bge-m3`` (transformers resolves the cache)
- python   ``AE_VEC_PY`` > the model venv (it carries torch and
           transformers; the engine venv carries neither)
- worker   ``AE_VEC_WORKER`` (a script path — the test seam) >
           ``<dir>/embed.py`` > the inline source below

The table is empty until ``ae vec build`` runs; the vec tier then
reports ``no vectors`` in stats/hints instead of failing, so the
migration is inert until deliberately populated.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import subprocess
import threading
import time

DEFAULT_MODEL_LABEL = "bge-m3"
MODEL_SUBDIR = "models/asset-vec"
DEFAULT_EMBED_DIR = os.path.expanduser("~/Documents/LLMs/bge-m3-embedder")
DEFAULT_VEC_PY = os.path.expanduser(
    "~/Documents/LLMs/StartLux-Decision-v1-venv/bin/python")
DEFAULT_BATCH = 64
DEFAULT_MAX_LEN = 512
DEFAULT_QUERY_MAX_LEN = 256
DEFAULT_TEXT_CHARS = 400
# The embedded path is capped — a long tree must not squeeze the
# description out of the window
PATH_MAX_CHARS = 160
# The text formula's version. "1" (implicit, pre-v7 rows) embedded the
# ABSOLUTE path; "2" embeds the root-relative path. Bump on any change
# to the vec_text composition.
TEXT_VER = "2"
# The bge-m3 retrieval instruction, opt-in via AE_VEC_QUERY_PREFIX:
# the official asymmetric usage (doc side bare, query side instructed),
# but the A/B on the journal's 14 real purposes measured bare queries
# at ~1.5x the recall of the instructed ones on catalog-style docs
# (16.4% vs 10.9% at k=10) — the instruction is tuned for passage
# retrieval, and these docs are short path+tags+desc lines
DEFAULT_QUERY_PREFIX = ""
_OFFICIAL_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："

_EMBED_WORKER = r"""
import base64, json, sys, time
import numpy as np
import torch
from transformers import AutoTokenizer, AutoModel

model_dir = sys.argv[1]
tok = AutoTokenizer.from_pretrained(model_dir)
dev = "mps" if torch.backends.mps.is_available() else "cpu"
dt = torch.float16 if dev == "mps" else torch.float32
try:
    model = AutoModel.from_pretrained(model_dir, dtype=dt)
except TypeError:
    model = AutoModel.from_pretrained(model_dir, torch_dtype=dt)
model.to(dev).eval()

@torch.no_grad()
def _embed(texts, batch, max_len):
    out = []
    for i in range(0, len(texts), batch):
        b = tok(texts[i:i + batch], padding=True, truncation=True,
                max_length=max_len, return_tensors="pt").to(dev)
        o = model(**b)
        v = o.last_hidden_state[:, 0]
        v = torch.nn.functional.normalize(v, p=2, dim=1)
        out.append(v.float().cpu().numpy().astype(np.float16))
    return (np.concatenate(out) if out
            else np.zeros((0, 1), dtype=np.float16))

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    t0 = time.monotonic()
    pairs = req["texts"]
    prefix = req.get("prefix") or ""
    vecs = _embed([prefix + t for _, t in pairs], req.get("batch", 64),
                  req.get("max_len", 512))
    print(json.dumps({"vecs": [[i, base64.b64encode(v.tobytes()).decode()]
                               for (i, _), v in zip(pairs, vecs)],
                      "ms": round((time.monotonic() - t0) * 1000, 1)}),
          flush=True)
"""


# ------------------------------------------------------------------ resolution

def embed_dir() -> str | None:
    """AE_VEC_DIR > repo models/asset-vec > the on-disk bge-m3
    embedder. None when nothing is installed."""
    env = os.environ.get("AE_VEC_DIR")
    if env:
        return env if os.path.isdir(env) else None
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    local = os.path.join(repo, MODEL_SUBDIR)
    if os.path.isdir(local):
        return local
    return DEFAULT_EMBED_DIR if os.path.isdir(DEFAULT_EMBED_DIR) else None


def embed_source() -> str | None:
    """Where the embedder dir came from — the DEFAULT_* fallback is a
    machine path, and `ae vec info` must say which is in play."""
    if os.environ.get("AE_VEC_DIR"):
        return "env AE_VEC_DIR"
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.isdir(os.path.join(repo, MODEL_SUBDIR)):
        return f"repo {MODEL_SUBDIR}"
    if os.path.isdir(DEFAULT_EMBED_DIR):
        return "default (machine path)"
    return None


def model_path() -> str | None:
    """The weights the worker loads: AE_VEC_MODEL_PATH > <dir>/model.
    LOCAL ONLY — no HF-id fallback: the library's privacy boundary is
    "the embedder never reaches the network", and an HF id would make
    a missing install silently download 2.3 GB (the worker additionally
    runs with the hub offline, so a stray id fails loudly instead)."""
    env = os.environ.get("AE_VEC_MODEL_PATH")
    if env:
        return env
    d = embed_dir()
    if d:
        local = os.path.join(d, "model")
        if os.path.isdir(local):
            return local
    return None


def query_prefix() -> str:
    """The retrieval instruction prepended to QUERIES (doc side bare —
    the model's asymmetric encoding). Empty string disables."""
    p = os.environ.get("AE_VEC_QUERY_PREFIX")
    return DEFAULT_QUERY_PREFIX if p is None else p


def embed_python() -> str | None:
    env = os.environ.get("AE_VEC_PY")
    if env and os.path.exists(env):
        return env
    return DEFAULT_VEC_PY if os.path.exists(DEFAULT_VEC_PY) else None


def model_label(explicit: str | None = None) -> str:
    """The provenance label a build writes — AE_VEC_MODEL > bge-m3.
    A rebuild with a different embedder passes its own label; the
    table keys on (asset_id, model) so both can coexist."""
    return explicit or os.environ.get("AE_VEC_MODEL") or DEFAULT_MODEL_LABEL


def worker_argv(py: str | None = None) -> list[str] | None:
    """[python, script|-c source, model_path] for the worker. The
    AE_VEC_WORKER env (a script path) is the test seam; then an
    embed.py in the embedder dir; then the inline source. A missing
    python or model path means no embedder — the error says what to
    install (the HF-id fallback is gone on purpose)."""
    py = py or embed_python()
    mp = model_path()
    if not py or not mp:
        return None
    env_w = os.environ.get("AE_VEC_WORKER")
    if env_w:
        return [py, env_w, mp]
    d = embed_dir()
    if d:
        script = os.path.join(d, "embed.py")
        if os.path.isfile(script):
            return [py, script, mp]
    return [py, "-c", _EMBED_WORKER, mp]


# ------------------------------------------------------------------ worker

class _Worker:
    """A lazily started embedder subprocess. One model load serves
    every request of the process (the probe's 15 replays pay it once);
    a dead pipe kills and the next request respawns. Stderr rides a
    drain thread into a small ring — "embedder died" without the last
    lines is a diagnosis, not a message."""

    _ERR_LINES = 30

    def __init__(self, argv: list[str]):
        self._argv = argv
        self._proc: subprocess.Popen | None = None
        self.loads = 0
        self._err: list[str] = []
        self._err_done = threading.Event()

    def err_tail(self) -> str:
        return "\n".join(self._err[-self._ERR_LINES:])

    def _ensure(self) -> subprocess.Popen:
        if self._proc is None or self._proc.poll() is not None:
            self._err = []
            self._err_done = threading.Event()
            self._proc = subprocess.Popen(
                self._argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, bufsize=1,
                env={**os.environ,
                     "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
            self.loads += 1
            threading.Thread(target=self._drain_err,
                             args=(self._proc,), daemon=True).start()
        return self._proc

    def _drain_err(self, proc: subprocess.Popen) -> None:
        try:
            for line in proc.stderr:
                self._err.append(line.rstrip("\n"))
                if len(self._err) > self._ERR_LINES * 2:
                    del self._err[:self._ERR_LINES]
        except (OSError, ValueError):
            pass
        finally:
            self._err_done.set()

    def request(self, req: dict, timeout: float) -> list[tuple[int, bytes]]:
        proc = self._ensure()
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        # The response line, read under a timeout — select.select is
        # sockets-only on Windows (WinError 10038 on a pipe handle,
        # the first CI run's Windows failure), so the read rides a
        # daemon thread + queue. A timed-out read leaks its thread
        # until the kill below closes the pipe — by design.
        q: queue.Queue = queue.Queue(maxsize=1)

        def _read() -> None:
            try:
                q.put(proc.stdout.readline())
            except (OSError, ValueError):
                q.put("")

        threading.Thread(target=_read, daemon=True).start()
        try:
            line = q.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(f"embedder: no answer in {timeout}s")
        if not line:
            # the drain thread may still be filling the ring — the
            # diagnosis is the point, so wait for it briefly
            self._err_done.wait(0.5)
            tail = self.err_tail()
            raise EOFError("embedder died" +
                           (f": {tail[-400:]}" if tail else ""))
        out = json.loads(line)
        return [(int(i), base64.b64decode(b)) for i, b in out["vecs"]]

    def kill(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.kill()
            self._proc.wait()
        self._proc = None


_WORKERS: dict = {}


def _get_worker(argv: list[str], fresh: bool = False) -> _Worker:
    key = tuple(argv)
    if fresh or key not in _WORKERS:
        _WORKERS.pop(key, None)
        _WORKERS[key] = _Worker(argv)
    return _WORKERS[key]


def embed_texts(texts: list[tuple[int, str]], *, batch: int = DEFAULT_BATCH,
                max_len: int = DEFAULT_MAX_LEN, timeout: float = 600.0,
                argv: list[str] | None = None,
                prefix: str | None = None) -> list[tuple[int, bytes]]:
    """Embed (id, text) pairs through the worker, batched. A dead pipe
    or a timeout respawns once and replays the batch (the model load
    is the slow part; the replay is the cheap half). `prefix` is the
    retrieval instruction — queries carry it, the doc side does not."""
    argv = argv or worker_argv()
    if argv is None:
        raise ValueError("no embedder (AE_VEC_PY / the model venv "
                         "and a model path are both required)")
    w = _get_worker(argv)
    out: list[tuple[int, bytes]] = []
    for i in range(0, len(texts), batch):
        chunk = texts[i:i + batch]
        req = {"texts": chunk, "batch": batch, "max_len": max_len}
        if prefix:
            req["prefix"] = prefix
        for attempt in (0, 1):
            try:
                out.extend(w.request(req, timeout if attempt == 0
                                     else timeout * 2))
                break
            except (TimeoutError, EOFError, OSError):
                w.kill()
                w = _get_worker(argv, fresh=True)
                if attempt == 1:
                    raise
    return out


def query_max_len() -> int:
    env = os.environ.get("AE_VEC_QUERY_MAX_LEN")
    try:
        return int(env) if env else DEFAULT_QUERY_MAX_LEN
    except ValueError:
        return DEFAULT_QUERY_MAX_LEN


def embed_query(text: str, *, max_len: int | None = None,
                timeout: float = 180.0) -> bytes | None:
    """One query vector, or None when no embedder answers (the vec
    tier degrades to the lexical one — a missing embedder is a
    coverage story, not a crash). The retrieval instruction rides
    with it — the doc side embeds bare, the asymmetry is the model's."""
    argv = worker_argv()
    if argv is None or not text or not text.strip():
        return None
    try:
        (vid, raw), = embed_texts([(0, text)], batch=1,
                                  max_len=max_len or query_max_len(),
                                  timeout=timeout, argv=argv,
                                  prefix=query_prefix())
    except (TimeoutError, EOFError, OSError, ValueError):
        return None
    return raw


# ------------------------------------------------------------------ embed text

def _rel_path(conn, asset_id: int) -> str:
    """``root_name/<path under the root>`` — the PORTABLE form of the
    primary path. The stored path is absolute (a machine prefix that
    means nothing to another machine and squeezes the token window);
    the root name carries the identity the prefix used to."""
    r = conn.execute(
        """SELECT l.path, ro.name AS root, ro.path AS root_path
             FROM locations l LEFT JOIN roots ro ON ro.root_id=l.root_id
            WHERE l.asset_id=? AND l.is_primary=1""", (asset_id,)).fetchone()
    if not r or not r["path"]:
        return ""
    path, rp = r["path"], r["root_path"] or ""
    if rp and path.startswith(rp):
        path = path[len(rp):].lstrip("/\\")
    root = r["root"] or ""
    path = f"{root}/{path}" if root else path
    # the embedded text must be platform-neutral — the portability the
    # whole version stamp exists for (Windows CI: backslash paths)
    return path.replace("\\", "/")[:PATH_MAX_CHARS]


def embedder_rev() -> str | None:
    """Identity hash of the weights directory's CONFIG files (config,
    tokenizer, module list) — a formula change or a weights swap under
    the same model label must be VISIBLE in the table, or two vector
    generations coexist under one label and cosines drift silently.
    None when no local dir (nothing to hash)."""
    import hashlib
    d = model_path()
    if not d or not os.path.isdir(d):
        return None
    names = ("config.json", "tokenizer_config.json", "tokenizer.json",
             "special_tokens_map.json", "sentencepiece.bpe.model",
             "modules.json", "sentence_bert_config.json",
             "config_sentence_transformers.json")
    h = hashlib.sha256()
    hit = False
    for fn in sorted(names):
        p = os.path.join(d, fn)
        if os.path.isfile(p):
            try:
                with open(p, "rb") as f:
                    h.update(fn.encode())
                    h.update(f.read())
                hit = True
            except OSError:
                continue
    return h.hexdigest()[:16] if hit else None


def vec_text(conn, asset_id: int, *, max_chars: int = DEFAULT_TEXT_CHARS,
             tags: list[str] | None = None) -> str:
    """What an asset is, in the order the embedder should weight it:
    the root-relative path (the corpus is organised by book/topic —
    the directory names carry the semantics), the tags, then the
    description (body first; manifest/OKF text behind it). The path is
    the root-relative form, so the embedded text — and the index built
    from it — is portable across machines."""
    from . import db as dbmod
    from . import search as search_mod
    parts: list[str] = []
    path = _rel_path(conn, asset_id)
    if path:
        parts.append(path)
    if tags is None:
        tags = [t["name"] for t in dbmod.tags_of(conn, asset_id)]
    if tags:
        parts.append("tags: " + ", ".join(tags))
    desc = None
    row = conn.execute("SELECT body FROM texts WHERE asset_id=?",
                       (asset_id,)).fetchone()
    if row and row[0]:
        desc = row[0]
    else:
        desc = search_mod._desc_text(conn, asset_id)
    if desc:
        parts.append(" ".join(desc.split())[:max_chars])
    return "\n".join(parts)


def _tags_by_asset(conn, ids: list[int]) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {i: [] for i in ids}
    if not ids:
        return out
    q = ",".join("?" * len(ids))
    for r in conn.execute(
            f"""SELECT at.asset_id, t.name FROM asset_tags at
                JOIN tags t ON t.tag_id=at.tag_id
                 WHERE at.asset_id IN ({q}) ORDER BY t.namespace, t.name""",
            ids):
        out[r["asset_id"]].append(r["name"])
    return out


# ------------------------------------------------------------------ table

def active_model(conn) -> str | None:
    """The model the vec tier uses when none is named — the most
    recently built one (a rebuild is the intent)."""
    r = conn.execute(
        """SELECT model FROM asset_vecs GROUP BY model
            ORDER BY MAX(built_at) DESC, COUNT(*) DESC LIMIT 1"""
    ).fetchone()
    return r["model"] if r else None


def _stale_count(conn, label: str, rev: str | None, max_len: int) -> int:
    """Rows of `label` built with a different formula generation —
    text_ver / embedder_rev / max_len all disagreeing with the current
    build parameters. NULL means pre-v7: formula unknown, i.e. stale
    (the review's silent-mixing case). The rev axis is skipped when no
    local weights dir exists to hash."""
    conds = ["(text_ver IS NULL OR text_ver != ?)"]
    params: list = [TEXT_VER]
    if rev is not None:
        conds.append("(embedder_rev IS NULL OR embedder_rev != ?)")
        params.append(rev)
    conds.append("(max_len IS NULL OR max_len != ?)")
    params.append(int(max_len))
    return conn.execute(
        f"SELECT COUNT(*) FROM asset_vecs WHERE model=? "
        f"AND ({' OR '.join(conds)})", [label] + params).fetchone()[0]


def text_composition(conn, sample: int = 2000) -> dict:
    """What the vec tier actually embeds — median character counts of
    the path / tags / description parts over a sample, plus the share
    of assets with a description. "Is this layer encoding semantics or
    filenames?" should be answerable without opening a file."""
    from . import search as search_mod
    import statistics
    n = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    step = max(1, n // max(1, sample))
    ids = [r[0] for r in conn.execute(
        """SELECT asset_id FROM assets
            WHERE asset_id % ? = 0 ORDER BY asset_id""", (step,))]
    paths, tags_n, descs = [], [], []
    with_desc = 0
    for aid in ids:
        p = _rel_path(conn, aid)
        paths.append(len(p))
        tags_n.append(len(", ".join(
            r["name"] for r in conn.execute(
                """SELECT t.name FROM asset_tags at JOIN tags t
                    ON t.tag_id=at.tag_id WHERE at.asset_id=?""", (aid,)))))
        row = conn.execute("SELECT body FROM texts WHERE asset_id=?",
                           (aid,)).fetchone()
        d = (row["body"] if row and row["body"]
             else search_mod._desc_text(conn, aid)) or ""
        descs.append(len(" ".join(d.split())))
        if d:
            with_desc += 1
    med = lambda xs: int(statistics.median(xs)) if xs else 0
    return {"sample": len(ids), "path_chars_med": med(paths),
            "tags_chars_med": med(tags_n), "desc_chars_med": med(descs),
            "with_desc_pct": (round(100.0 * with_desc / len(ids), 1)
                              if ids else None)}


def vec_info(conn) -> dict:
    rev = embedder_rev()
    models = []
    for r in conn.execute(
            """SELECT model, COUNT(*) AS n, MIN(dim) AS dim_min,
                      MAX(dim) AS dim_max, SUM(LENGTH(vec)) AS bytes,
                      MAX(built_at) AS latest,
                      MIN(text_ver) AS tv_min, MAX(text_ver) AS tv_max,
                      MIN(embedder_rev) AS rv_min, MAX(embedder_rev) AS rv_max,
                      MIN(max_len) AS ml_min, MAX(max_len) AS ml_max
                 FROM asset_vecs GROUP BY model ORDER BY latest DESC"""):
        models.append({"model": r["model"], "assets": r["n"],
                       "dim": (r["dim_min"] if r["dim_min"] == r["dim_max"]
                               else f"{r['dim_min']}-{r['dim_max']}"),
                       "mb": round((r["bytes"] or 0) / 1e6, 1),
                       "latest": r["latest"],
                       "text_ver": (r["tv_min"] if r["tv_min"] == r["tv_max"]
                                    else f"{r['tv_min']}/{r['tv_max']}"),
                       "embedder_rev": (r["rv_min"] if r["rv_min"] == r["rv_max"]
                                        else f"{r['rv_min']}/{r['rv_max']}"),
                       "max_len": (r["ml_min"] if r["ml_min"] == r["ml_max"]
                                   else f"{r['ml_min']}/{r['ml_max']}"),
                       "stale": _stale_count(
                           conn, r["model"], rev, DEFAULT_MAX_LEN)})
    total = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    active = active_model(conn)
    embedded = next((m["assets"] for m in models
                     if m["model"] == active), 0)
    out = {"models": models, "assets": total, "active": active,
           "embedded": embedded,
           "coverage_pct": (round(100.0 * embedded / total, 1)
                            if total else None),
           "dir": embed_source(), "model_path": model_path(),
           "python": embed_python(), "text_ver": TEXT_VER,
           "embedder_rev": rev}
    if total:
        out["composition"] = text_composition(conn)
    return out


def prune_orphans(conn) -> int:
    """Vectors whose asset is gone (the FK cascade covers gc; this is
    the manual half for databases predating the cascade)."""
    n = conn.execute(
        """DELETE FROM asset_vecs WHERE asset_id NOT IN
           (SELECT asset_id FROM assets)"""
    ).rowcount
    conn.commit()
    return n or 0


# ------------------------------------------------------------------ build

def build(conn, *, model: str | None = None, limit: int | None = None,
          rebuild: bool = False, prune: bool = False,
          batch: int = DEFAULT_BATCH, max_len: int = DEFAULT_MAX_LEN,
          text_chars: int = DEFAULT_TEXT_CHARS, timeout: float = 3600.0,
          progress=None) -> dict:
    """Embed every asset the model does not have yet — incremental by
    construction (a rescan adds assets; the next build fills them).
    `rebuild` replaces the model's rows; `prune` drops orphans first.
    Commits per batch, so an interrupted build resumes where it
    stopped. Every row is stamped with text_ver / embedder_rev /
    max_len; a build that finds rows of the same label stamped with a
    DIFFERENT generation refuses (without --rebuild) instead of mixing
    them silently."""
    from . import db as dbmod
    t0 = time.monotonic()
    label = model_label(model)
    argv = worker_argv()
    if argv is None:
        raise ValueError("no embedder (AE_VEC_PY / the model venv "
                         "and a model path are both required)")
    rev = embedder_rev()
    stale = _stale_count(conn, label, rev, max_len)
    if stale and not rebuild:
        raise ValueError(
            f"{stale} rows of '{label}' carry a different generation "
            f"(text_ver {TEXT_VER}, embedder_rev {rev or '?'}, "
            f"max_len {max_len}) — rerun with --rebuild")
    if rebuild:
        conn.execute("DELETE FROM asset_vecs WHERE model=?", (label,))
        conn.commit()
    pruned = prune_orphans(conn) if prune else 0
    done = conn.execute(
        "SELECT COUNT(*) FROM asset_vecs WHERE model=?", (label,)
    ).fetchone()[0]
    sql = ("""SELECT a.asset_id FROM assets a
               WHERE a.asset_id NOT IN (SELECT asset_id FROM asset_vecs
                                         WHERE model=?)
               ORDER BY a.asset_id""")
    params: list = [label]
    if limit:
        sql += " LIMIT ?"
        params.append(int(limit))
    ids = [r["asset_id"] for r in conn.execute(sql, params)]
    dim: int | None = None
    built = 0
    w = _get_worker(argv)
    for i in range(0, len(ids), batch):
        chunk = ids[i:i + batch]
        tags_by = _tags_by_asset(conn, chunk)
        texts = [(aid, vec_text(conn, aid, max_chars=text_chars,
                                tags=tags_by.get(aid, []))) for aid in chunk]
        req = {"texts": texts, "batch": batch, "max_len": max_len}
        for attempt in (0, 1):
            try:
                vecs = w.request(req, timeout if attempt == 0
                                 else timeout * 2)
                break
            except (TimeoutError, EOFError, OSError):
                w.kill()
                w = _get_worker(argv, fresh=True)
                if attempt == 1:
                    raise
        now = dbmod.now_iso()
        for (aid, _), (vid, raw) in zip(texts, vecs):
            d = len(raw) // 2
            if dim is None:
                dim = d
            elif d != dim:
                raise ValueError(f"mixed dims in build: {d} vs {dim}")
            conn.execute(
                """INSERT INTO asset_vecs(asset_id, model, dim, vec,
                                          built_at, text_ver, embedder_rev,
                                          max_len)
                   VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(asset_id, model) DO UPDATE
                   SET vec=excluded.vec, dim=excluded.dim,
                       built_at=excluded.built_at,
                       text_ver=excluded.text_ver,
                       embedder_rev=excluded.embedder_rev,
                       max_len=excluded.max_len""",
                (vid, label, d, raw, now, TEXT_VER, rev, max_len))
        conn.commit()
        built += len(chunk)
        if progress:
            progress(built, len(ids))
    return {"model": label, "dim": dim, "built": built, "already": done,
            "pruned": pruned, "total": built + done,
            "ms": round((time.monotonic() - t0) * 1000, 1),
            "batch": batch, "max_len": max_len, "loads": w.loads,
            "text_ver": TEXT_VER, "embedder_rev": rev}


# ------------------------------------------------------------------ cosine

_MAT_CACHE: dict = {}


def _db_path(conn) -> str:
    return conn.execute("PRAGMA database_list").fetchone()[2]


def _matrix(conn, model: str):
    """The model's vectors as one fp32 matrix — cached per
    (db, model, count, latest built_at), so the probe's replays load
    once. fp16 storage, fp32 compute (numpy has no fp16 BLAS)."""
    import numpy as np
    stat = conn.execute(
        """SELECT COUNT(*), COALESCE(MAX(built_at), '') FROM asset_vecs
            WHERE model=?""", (model,)).fetchone()
    key = (_db_path(conn), model, stat[0], stat[1])
    hit = _MAT_CACHE.get(key)
    if hit is not None:
        return hit
    ids: list[int] = []
    vecs = []
    for r in conn.execute(
            """SELECT asset_id, vec FROM asset_vecs WHERE model=?
                ORDER BY asset_id""", (model,)):
        ids.append(r["asset_id"])
        vecs.append(np.frombuffer(r["vec"], dtype=np.float16)
                    .astype(np.float32))
    mat = np.stack(vecs) if vecs else np.zeros((0, 1), np.float32)
    _MAT_CACHE[key] = (ids, mat)
    return _MAT_CACHE[key]


def cosine_top(conn, qvec: bytes, k: int, model: str | None = None,
               ) -> list[tuple[int, float]]:
    """Top-k by cosine (both sides are L2-normalised, so the dot IS
    the cosine). Brute force — 38k x 1024 is milliseconds."""
    import numpy as np
    model = model or active_model(conn)
    if not model:
        return []
    ids, mat = _matrix(conn, model)
    if not ids:
        return []
    q = np.frombuffer(qvec, dtype=np.float16).astype(np.float32)
    sims = mat @ q
    k = min(k, len(ids))
    idx = np.argpartition(-sims, k - 1)[:k]
    idx = idx[np.argsort(-sims[idx])]
    return [(ids[i], round(float(sims[i]), 4)) for i in idx]


# ------------------------------------------------------------------ recall

def recall_rows(conn, have: set[int], query: str, k: int,
                model: str | None, conds: list[str], params: list,
                stats: dict | None = None) -> list[tuple[int, float]]:
    """The vec tier's MEMBERSHIP half: embed the query, cosine-top
    (3k over-fetch so the filter cannot under-fill), apply the SAME
    filter WHERE the lexical tiers used, dedup against `have`, take k.
    The merge/displacement lives in search() — the quota applies to the
    RETURNED window, because the diverse fold's over-fetch window
    would slice a union's tail members away. `stats["vec"]` records
    what happened (model, added, ms, or the error that degraded it to
    the lexical tier)."""
    t0 = time.monotonic()
    st = stats.setdefault("vec", {}) if stats is not None else {}
    model = model or active_model(conn)
    if not model:
        st.update({"model": None, "error": "no vectors built"})
        return []
    st["model"] = model
    q = embed_query(query)
    if q is None:
        st["error"] = "embed failed"
        return []
    st["embed_ms"] = round((time.monotonic() - t0) * 1000, 1)
    cands = cosine_top(conn, q, k * 3, model)
    out: list[tuple[int, float]] = []
    if cands:
        qm = ",".join("?" * len(cands))
        where = (" AND " + " AND ".join(conds)) if conds else ""
        ok = {r["asset_id"] for r in conn.execute(
            f"SELECT a.asset_id FROM assets a"
            f" WHERE a.asset_id IN ({qm}){where}",
            [i for i, _ in cands] + list(params))}
        out = [(i, s) for i, s in cands if i in ok and i not in have][:k]
    st["k"] = k
    st["added"] = len(out)
    st["ms"] = round((time.monotonic() - t0) * 1000, 1)
    return out