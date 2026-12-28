"""Shared helpers for asset-engine.

`norm_tag` is shared by tags and aliases; `split_tag` maps a display tag
(``style:manim``, bare ``椭圆``) to ``(namespace, local)``. Source priority for
tag/relation provenance is manual > rule > manifest > scan. Row shapes live
in SQLite; the engine reads them as dicts / sqlite3.Row (REVIEW C.1: the
twelve never-instantiated dataclasses are gone).
"""

from __future__ import annotations

import unicodedata

SOURCE_RANK = {"scan": 0, "manifest": 1, "rule": 2, "manual": 3, "session": 4}


def norm_tag(name: str) -> str:
    """NFC-normalize; lowercase; fold spaces to underscores; strip. Shared by
    tags/aliases (NFC/NFD ``café`` must be one tag)."""
    return unicodedata.normalize("NFC", str(name)).strip().lower().replace(" ", "_")


def split_tag(name: str) -> tuple[str, str]:
    """``style:manim`` -> ``('style', 'manim')``; bare ``椭圆`` -> ``('tag', '椭圆')``.

    A leading colon (empty namespace) is not a namespace.
    """
    s = str(name).strip()
    if ":" in s:
        ns, _, rest = s.partition(":")
        if ns and rest:
            return ns.strip(), rest.strip()
    return "tag", s


def tag_display(namespace: str, local: str) -> str:
    """Inverse of split_tag: ``('style', 'manim')`` -> ``style:manim``.
    Idempotent on the namespace prefix — tags store the DISPLAY form
    (``name='subject:zz'``), so a consumer passing (namespace, t.name)
    must not render ``subject:subject:zz`` (the session tag snapshot
    did)."""
    if namespace == "tag":
        return local
    if local.casefold().startswith(namespace.casefold() + ":"):
        return local
    return f"{namespace}:{local}"


