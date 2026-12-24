"""Dataclasses and shared helpers for asset-engine.

`norm_tag` is shared by tags and aliases; `split_tag` maps a display tag
(``style:manim``, bare ``椭圆``) to ``(namespace, local)``. Source priority for
tag/relation provenance is manual > rule > manifest > scan.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

SOURCE_RANK = {"scan": 0, "manifest": 1, "rule": 2, "manual": 3}


def norm_tag(name: str) -> str:
    """NFC-normalize; lowercase; fold spaces to underscores; strip. Shared by
    tags/aliases (P2-20: NFC/NFD ``café`` must be one tag)."""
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
    """Inverse of split_tag: ``('style', 'manim')`` -> ``style:manim``."""
    return local if namespace == "tag" else f"{namespace}:{local}"


@dataclass
class Asset:
    asset_id: int
    sha256: str
    bytes: int
    ext: str | None = None
    mime: str | None = None
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None
    category: str | None = None
    kind: str | None = None
    subtype: str | None = None
    topic: str | None = None
    project: str | None = None
    status: str = "ok"  # ok | missing | unlinked
    lifecycle: str = "active"  # active | superseded | generated | quarantined
    rating: float | None = None
    rating_note: str | None = None
    mtime_ns: int | None = None
    first_seen: str = ""
    last_seen: str = ""
    meta: str | None = None  # JSON: extracted/annotated info (EAV escape hatch)


@dataclass
class Location:
    location_id: int
    asset_id: int
    root_id: int | None
    path: str
    inode: int | None = None
    size: int | None = None
    mtime_ns: int | None = None
    is_primary: int = 0
    note: str | None = None


@dataclass
class Tag:
    tag_id: int
    name: str
    norm: str
    namespace: str = "tag"
    description: str | None = None


@dataclass
class Work:
    work_id: int
    title: str
    kind: str = "book"  # book | topic | project | series
    dir: str | None = None
    root_id: int | None = None
    status: str = "active"
    meta: str | None = None


@dataclass
class WorkPart:
    work_id: int
    asset_id: int
    role: str  # source | original_md | translation | figure | render | draft | supplement
    position: int | None = None
    note: str | None = None


@dataclass
class Relation:
    relation_id: int
    src_id: int
    dst_id: int
    type: str  # generated-by | version-of | translation-of | part-of | duplicate-of | variant-of | source-of
    note: str | None = None
    source: str = "manual"
    created_at: str = ""


@dataclass
class Rights:
    asset_id: int
    license: str | None = None
    credit: str | None = None
    attribution_required: int = 0
    publishable: int = 1
    note: str | None = None


@dataclass
class Provenance:
    provenance_id: int
    asset_id: int
    source_path: str | None = None
    source_root: str | None = None
    harvested_by: str | None = None
    harvested_at: str | None = None
    note: str | None = None


@dataclass
class TextRow:
    asset_id: int
    kind: str | None = None
    chars: int | None = None
    truncated: int = 0
    extracted_at: str | None = None


@dataclass
class Collection:
    collection_id: int
    name: str
    parent_id: int | None = None
    kind: str = "manual"
    description: str | None = None
    created_at: str = ""


@dataclass
class OptimizeRun:
    run_id: int
    kind: str  # report | apply
    rules: str | None = None
    started_at: str = ""
    finished_at: str | None = None
    summary: str | None = None


@dataclass
class OptimizeProposal:
    proposal_id: int
    run_id: int
    asset_id: int
    rule: str
    action: str  # tag | untag | rate | lifecycle | relate | quarantine
    payload: str  # JSON
    state: str = "proposed"  # proposed | applied | rejected
    decided_by: str | None = None
    decided_at: str | None = None