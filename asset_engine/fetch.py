"""``ae fetch`` — the optional external adapter (R18 §2.8, agent feedback
④/⑧).

One source (Wikimedia Commons), image search → download at a standard
width → import with rights/provenance. The coverage gap the reviews kept
measuring ("Aristotle / Avignon / Gerson: 0 media hits, only doc bodies —
the corpus lacks the subject") is a SUPPLY problem: the agent fetches
externally and deposits. This module makes that one command instead of
curl + import + hand-written rights.

Boundaries (from the review, deliberately narrow):
- stdlib ``urllib`` only — no httpx, no requests
- a real ``User-Agent`` + backoff with jitter on 429/5xx (Commons rate
  limits are the norm, not the exception)
- sha256-of-URL cache — a re-fetch of a known URL costs no request
- the standard width table (1280/960/500/330) — thumburl, not the full
  file, unless the thumb IS the file
- rights: per-file imageinfo extmetadata, or forced ``--license`` /
  ``--credit``; a provenance row per fetched asset
- NOT a crawler, NOT a general downloader: search → fetch → import.

``search_fn``/``fetch_fn`` are injectable for tests (no CI network).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request

WIDTHS = (1280, 960, 500, 330)   # the standard thumbnail-width table
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
WIKI_REST = "https://en.wikipedia.org/api/rest_v1"
_RETRY_CODES = (429, 500, 502, 503, 504)
# MediaWiki error bodies that mean "throttled" — a 200 with an error body,
# so the HTTP-level backoff never fires (feedback ③/④ shape)
_BUSY_CODES = ("cirrussearch-too-busy", "ratelimited", "maxlag-exceeded",
               "readonly")


def _ua() -> str:
    from . import __version__
    return (f"asset-engine/{__version__} (fetch adapter; "
            f"+https://github.com/cooper-atelier/asset-engine)")


def cache_key(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:16]


def _get(url: str, ua: str, retries: int = 4, timeout: float = 30.0):
    """GET with backoff+jitter on 429/5xx. Returns (bytes, headers)."""
    delay = 1.0
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": ua})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            if exc.code not in _RETRY_CODES or attempt == retries:
                raise
        except urllib.error.URLError:
            if attempt == retries:
                raise
        time.sleep(delay + random.uniform(0, 0.5))
        delay *= 2
    raise RuntimeError("unreachable")  # pragma: no cover


def _api_json(url: str, ua: str, retries: int = 2, timeout: float = 30.0) -> dict:
    """GET + JSON with backoff on the MediaWiki THROTTLE BODIES (a 200
    with {"error": {"code": "cirrussearch-too-busy-error", ...}} — the
    HTTP-level 429 backoff in ``_get`` never fires for those)."""
    delay = 1.0
    data: dict = {}
    for attempt in range(retries + 1):
        raw, _ = _get(url, ua, retries=1, timeout=timeout)
        data = json.loads(raw)
        code = str((data.get("error") or {}).get("code", ""))
        if not any(code.startswith(b) for b in _BUSY_CODES):
            return data
        if attempt < retries:
            time.sleep(delay + random.uniform(0, 0.5))
            delay *= 2
    return data


def _parse_pages(data: dict) -> list[dict]:
    """query.pages -> the fetch item shape (imageinfo extmetadata ->
    license/credit)."""
    out = []
    for page in ((data.get("query") or {}).get("pages") or {}).values():
        ii = (page.get("imageinfo") or [{}])[0]
        if not ii.get("url"):
            continue
        meta = ii.get("extmetadata") or {}

        def _meta(key):
            v = meta.get(key)
            if not isinstance(v, dict):
                return None
            # extmetadata values carry HTML (spans/entities) — strip it
            return re.sub(r"<[^>]+>", "", str(v.get("value") or "")).strip()

        out.append({
            "title": page.get("title", ""),
            "url": ii["url"],
            "thumb_url": ii.get("thumburl") or ii["url"],
            "width": ii.get("width"), "height": ii.get("height"),
            "license": _meta("LicenseShortName") or _meta("License"),
            "credit": _meta("Artist"),
            "pageurl": ii.get("descriptionurl") or "",
        })
    return out


def _rest_medialist(query: str, width: int, limit: int, api: str,
                    ua: str, rest: str) -> list[dict]:
    """The endpoint ladder's second rung (SKILL recipe): Wikipedia REST
    media-list — the least-throttled source — then ONE Commons imageinfo
    call by titles (maxlag=3, no cirrus search backend) for the thumbs,
    licenses and credits."""
    title = query.strip().replace(" ", "_")
    try:
        raw, _ = _get(f"{rest}/page/media-list/{urllib.parse.quote(title)}",
                      ua, retries=1)
        data = json.loads(raw)
    except (OSError, urllib.error.URLError, ValueError):
        return []
    names: list[str] = []
    for item in data.get("media") or []:
        if item.get("type") != "image":
            continue
        t = item.get("title") or ""
        if t.startswith("File:") and t not in names:
            names.append(t)
        if len(names) >= limit:
            break
    if not names:
        return []
    params = {
        "action": "query", "format": "json",
        "titles": "|".join(names),
        "prop": "imageinfo", "iiprop": "url|mime|size|extmetadata",
        "iiurlwidth": str(width), "maxlag": "3",
    }
    return _parse_pages(_api_json(api + "?" + urllib.parse.urlencode(params),
                                  ua))


def search_commons(query: str, limit: int = 10, width: int = 1280,
                   api: str = COMMONS_API, ua: str | None = None,
                   rest: str = WIKI_REST) -> list[dict]:
    """Commons image search: generator=search + imageinfo with the thumb
    at the requested standard width. On throttle (cirrussearch-too-busy
    after the JSON-layer backoff) or an empty hit set, fall down the
    ladder to the Wikipedia REST media-list + imageinfo-by-titles path.
    Returns [{title, url, thumb_url, width, height, license, credit,
    pageurl}]."""
    ua = ua or _ua()
    params = {
        "action": "query", "format": "json",
        "generator": "search", "gsrsearch": f"filetype:bitmap {query}",
        "gsrnamespace": "6", "gsrlimit": str(min(max(limit, 1), 50)),
        "prop": "imageinfo", "iiprop": "url|mime|size|extmetadata",
        "iiurlwidth": str(width),
    }
    data = _api_json(api + "?" + urllib.parse.urlencode(params), ua)
    items = _parse_pages(data)
    if not items:
        items = _rest_medialist(query, width, limit, api, ua, rest)
    return items


def fetch_urls(urls: list[tuple[str, str]], cache_dir: str,
               ua: str | None = None, retries: int = 4) -> list[dict]:
    """Download (url, filename) pairs into the cache, keeping the
    HUMAN-READABLE filename (the import hardlinks it into the deposit
    dir under that name). A ``.url`` marker beside each file records the
    source URL, so a cache hit requires the same name AND the same URL.
    Returns [{url, path, cached, bytes}] — ``path`` is the cached file."""
    ua = ua or _ua()
    os.makedirs(cache_dir, exist_ok=True)
    results = []
    for url, name in urls:
        dest = os.path.join(cache_dir, name)
        marker = dest + ".url"
        if (os.path.exists(dest) and os.path.getsize(dest) > 0
                and os.path.exists(marker)):
            try:
                with open(marker, encoding="utf-8") as f:
                    if f.read() == url:
                        results.append({"url": url, "path": dest,
                                        "cached": True,
                                        "bytes": os.path.getsize(dest)})
                        continue
            except OSError:
                pass
        raw, _ = _get(url, ua, retries=retries)
        with open(dest, "wb") as f:
            f.write(raw)
        with open(marker, "w", encoding="utf-8") as f:
            f.write(url)
        results.append({"url": url, "path": dest, "cached": False,
                        "bytes": len(raw)})
    return results


def fetch(conn, query: str, *, source: str = "commons", limit: int = 10,
          width: int = 1280, out_dir: str = "fetch-out",
          cache_dir: str | None = None, license_: str | None = None,
          credit: str | None = None, role: str = "source",
          work_id: int | None = None, root: str | None = None,
          purpose: str | None = None, session: str | None = None,
          allow_closed: bool = False,
          api: str = COMMONS_API,
          ua: str | None = None, search_fn=None, fetch_fn=None) -> dict:
    """search → download (cache) → import (hardlink into out_dir) →
    per-file rights + provenance. ``source`` is reserved for a second
    adapter later; today only ``commons``. ``root``/``out_dir`` follow
    the import contract: out_dir must live under the target root."""
    from . import db as dbmod
    from . import importer as importer_mod

    if source != "commons":
        raise ValueError(f"unknown source: {source!r} (commons)")
    width = width if width in WIDTHS else min(WIDTHS, key=lambda w: abs(w - width))
    search_fn = search_fn or search_commons
    fetch_fn = fetch_fn or fetch_urls
    out_dir = os.path.abspath(os.path.expanduser(out_dir))
    if cache_dir is None:
        cache_dir = os.path.join(
            os.environ.get("XDG_CACHE_HOME")
            or os.path.expanduser("~/.cache"),
            "asset-engine", "fetch")

    items = search_fn(query, limit=limit, width=width, api=api, ua=ua)
    if not items:
        return {"source": source, "query": query, "found": 0, "width": width,
                "items": [], "imported": 0,
                "out_dir": out_dir, "cache_dir": cache_dir}

    urls = []
    for it in items:
        ext = os.path.splitext(urllib.parse.urlparse(it["url"]).path)[1] or ".jpg"
        name = it["title"].rsplit("/", 1)[-1]
        if name.startswith("File:"):
            name = name[5:]
        # filesystem-safe (a colon in a Windows filename is a different
        # file); fall back to the cache key
        name = re.sub(r'[\\/:*?"<>|]', "_", name) or (cache_key(it["url"]) + ext)
        if not name.lower().endswith(ext.lower()):
            name += ext
        urls.append((it["thumb_url"], name))
    downloaded = fetch_fn(urls, cache_dir, ua=ua)

    # name -> Commons item, so the import result maps back to rights.
    # already_present entries have dest=None but keep their src — match
    # on either so a re-fetch still reports the assets (R18 polish).
    by_name = {os.path.basename(d["path"]): (it, d)
               for it, d in zip(items, downloaded)}
    result = importer_mod.import_paths(
        conn, [d["path"] for d in downloaded], to=out_dir, root=root,
        link="hardlink", role=role, work_id=work_id, purpose=purpose,
        session=session, allow_closed=allow_closed)
    conn.commit()

    now = dbmod.now_iso()
    fetched = []
    for entry in result.get("items", []):
        dest = entry.get("dest") or ""
        src = entry.get("src") or ""
        key = os.path.basename(dest) or os.path.basename(src)
        it, dl = by_name.get(key, (None, None))
        if it is None:
            continue
        aid = entry.get("asset_id")
        lic = license_ or it.get("license")
        cr = credit or it.get("credit")
        if aid is not None:
            conn.execute(
                "INSERT INTO rights(asset_id, license, credit) VALUES(?,?,?) "
                "ON CONFLICT(asset_id) DO UPDATE SET "
                "license=excluded.license, credit=excluded.credit",
                (aid, lic, cr))
            conn.execute(
                "INSERT INTO provenance(asset_id, source_path, source_root, "
                "harvested_by, harvested_at, note) VALUES(?,?,?,?,?,?)",
                (aid, it["url"], None, f"ae fetch ({source})", now,
                 json.dumps({"title": it["title"], "pageurl": it["pageurl"],
                             "credit_raw": it.get("credit")},
                            ensure_ascii=False)))
        fetched.append({"title": it["title"], "url": it["url"],
                        "dest": dest or src, "asset_id": aid,
                        "license": lic, "credit": cr,
                        "cached": dl["cached"] if dl else None})
    conn.commit()
    return {"source": source, "query": query, "found": len(items),
            "width": width, "items": fetched,
            "imported": len(fetched), "errors": result.get("errors", []),
            "out_dir": out_dir, "cache_dir": cache_dir}