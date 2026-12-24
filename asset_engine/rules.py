"""Default classification rules: topics, styles, licenses, doc kinds,
book-dir conventions.

The rule sets (``TOPIC_RULES``, ``TOPIC_STYLES``, license normalization,
doc-kind + md-tag heuristics, subtype rules) are a **starter kit ported from
the author's curation pipeline** — keyword lists tuned to a large
Chinese/English math-art corpus. Edit them to fit your corpus; nothing here
is path- or root-name-specific except the generic book-dir conventions
(``fig/``, ``media/videos/``, ``partial_movie_files/``, ``zh/``) used for
category/role inference.

``category_for`` decides from the path alone; the caller (classify.py)
NULL-fills, so adopted facets always win.
"""

from __future__ import annotations

import os
import re

from . import formats

# ------------------------------------------------------------------ topic rules (ported verbatim)

TOPIC_RULES = [
    ("astronomy", r"astronom|ptolemy|almagest|行间读天|astrolog|天遇|kepler|tycho|galileo|copernic|天文"),
    ("theology_mysticism", r"theolog|神学|mystic|神秘|kabbal|hermetic|circles of power|miracles|theology_arithmetic|religio|gnostic|alchem|aquinas|augustine|divine|angel|the eye of the master|eye-of-the-master|共济会|freemason"),
    ("sacred_geometry", r"sacred|神圣几何|starcut|timaeus|蒂迈欧|golden_ratio|golden ratio|seed_of_life|seed to yinyang|yinyang|vesica|形式的宇宙|Book_形体与图|sacred_geometry"),
    ("probability_stats", r"probabilit|statistic|chance|clt|central.limit|pearson|quetelet|lutzen|distribution|stochastic|随机|概率|统计"),
    ("physics", r"qed|quantum|effective theories|renormal|重整化|wick|stein_equation|hamilton|哈密尔顿|虚功|virtual.work|statics|mechanic|可畏的对称|einstein|thermo|heat|singular_limit|normal_ordering|hypercube_bell|field theory|gauge|relativity|cosmolog|maxwell|electromagnet|physics|物理|场论|力学|Dim Paradise"),
    ("computing", r"metainterface|galloway|protocol|network|computation|algorithm|turing|cyber|计算|算法"),
    ("analysis_dynamics", r"complex.analysis|complex.dynamics|functional.analysis|asymptotic|calculus|differential|dynamics|laplace|fourier|hypergeom|超几何|gamma|liouville|special.functions|wallis|de bruijn|approx|variation|算子|operator|infinite_determinant|green_|fredholm|rkhs|kernel|boundary|elliptic|riemann|analytic|分析|微积分|变分|When Least Is Best|Goldstine|鞍点|analyst_berkeley|higher-calc"),
    ("geometry", r"geometry|polytope|polyhedr|coxeter|hilbert|fourth.dimension|fourth_dimension|第四维|topolog|lattice|torus|spherical|triangulation|graph.theory|graphtheory|euler.s.gem|eulers.gem|形体与图|椭圆|ellipse|conic|projective|isometric|几何|拓扑|多面体|synergetics|fuller|symmetry|对称|loom|Connections-Geometric|Impossibility-of-Squaring|Klein|imaginary-tale|мнимости|trees|8/fig|7/fig|5/fig|5/anime|7/figs|9/figs|Klein-Icosahedron|circle_to_square"),
    ("history_culture", r"history|polity|france|flatland|平面国|book_v2|book_v3|book_|Cube|kircher|文化|历史"),
    ("math", r"is maths real|euler|prime|素数|galois|abel|algebra|group|number.theory|mathemat|math|symmetry|theoretical|数论|代数|数学|hidden-harmony|equation_unsolved|Platos-Ghost|Leibniz-in-Paris|Hoene_Wronski|book_v2|book_v3|2/fig"),
    ("art_architecture", r"architect|art|painting|gothic|eye.of.the.master|image|视觉|艺术|建筑"),
]
TOPIC_RULES = [(t, re.compile(p, re.I)) for t, p in TOPIC_RULES]

TOPIC_STYLES = {
    "math": ["clean-math", "editorial-print", "modern-tech"],
    "geometry": ["clean-math", "editorial-print", "modern-tech"],
    "analysis_dynamics": ["clean-math", "editorial-print", "modern-tech"],
    "probability_stats": ["clean-math", "editorial-print", "modern-tech"],
    "astronomy": ["clean-math", "editorial-print", "modern-tech", "nocturne"],
    "physics": ["clean-math", "editorial-print", "modern-tech"],
    "computing": ["modern-tech", "clean-math", "editorial-print"],
    "sacred_geometry": ["gothic", "manuscript", "nocturne", "editorial-print"],
    "theology_mysticism": ["gothic", "manuscript", "nocturne", "editorial-print"],
    "history_culture": ["gothic", "manuscript", "editorial-print"],
    "art_architecture": ["gothic", "manuscript", "editorial-print", "nocturne"],
    "other": ["editorial-print"],
}

STOP_TOKENS = {
    "fig", "figs", "figure", "figures", "image", "images", "img", "plate", "plates",
    "final", "preview", "cover", "contents", "page", "pages", "scan", "untitled",
    "chapter", "chapters", "book", "art", "the", "and", "for", "with", "from",
    "markdown", "md", "zh", "en", "chinese", "中文", "翻译", "版", "图", "插图",
    "source", "sources", "copy", "new", "old", "test", "tmp", "temp", "src",
    "p", "pp", "no", "part", "vol", "volume", "epub", "png", "jpg", "jpeg", "gif",
    "svg", "py", "json", "tex", "html", "re", "ocr", "comparison", "output", "out",
}

BOOK_RE = re.compile(
    r"(?ix)(fig|figure|plate|^img[_-]?\d|^image[_-]?\d|^i_\d|_epub_|^p\d+|[-_/]p\d+"
    r"|^pg\d+|^art_p|^[ef]\d{3,}|^iv\d+|^chap|_p\d+_fig|^\d{2}_p\d+|^\d{3,}"
    r"|^hilbert-fig|^polyhedrists-|^livi_|^cover|^-fig\d|_fig\d|^gt-fig|^eg-fig"
    r"|^figure[-_]|^plate[-_]|^chart[-_]|^graph[-_]|^ch\d+[-_])"
)
PREVIEW_RE = re.compile(
    r"(?i)(preview|contact|screenshot|pasted|untitled|placeholder|overview|final[-_]?act)"
)


def tokenize(text: str) -> list[str]:
    toks = re.findall(r"[a-zA-Z][a-zA-Z0-9]{2,}|[\u4e00-\u9fff]{2,}", text.lower())
    return [t for t in toks if t not in STOP_TOKENS and not t.isdigit()]


def classify_topic(rel: str) -> str:
    for topic, rx in TOPIC_RULES:
        if rx.search(rel):
            return topic
    return "other"


def project_slug(key: str) -> str:
    s = key.replace("/", "__").replace("\\", "__")
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_.\-]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "root"


def parse_rel(rel: str):
    """return (project_key, proj_slug, subpath_after_fig, topic) for a
    root-relative path."""
    parts = rel.split("/")
    idx = None
    for i, p in enumerate(parts[:-1]):
        pl = p.lower()
        if pl in ("fig", "figs", "anime", "anime2") or pl.startswith(("fig-", "fig_", "anime-", "anime_")):
            idx = i
            break
    if idx is None:
        idx = max(0, len(parts) - 2)
    project_key = "/".join(parts[:idx]) if idx > 0 else "root"
    subpath = "/".join(parts[idx + 1:]) if idx + 1 < len(parts) else parts[-1]
    return project_key, project_slug(project_key), subpath, classify_topic(rel)


# ------------------------------------------------------------------ licenses / docs (ported)

def normalize_license(raw: str) -> str:
    s = raw.strip()
    up = s.upper()
    if not s:
        return "unknown"
    if "CC0" in up:
        return "CC0"
    if "CC BY" in up or "CC-BY" in up:
        m = re.search(r"CC\s*BY\s*([0-9.]+)", s, re.I)
        ver = m.group(1) if m else ""
        return "CC-BY" + ("-" + ver if ver else "")
    if "PUBLIC DOMAIN" in up or "NO RESTRICTIONS" in up or up == "PD":
        return "PD"
    if "OFL" in up:
        return "OFL-1.1"
    if "MIT" in up:
        return "MIT"
    return s


def doc_kind(rel: str) -> str:
    n = os.path.basename(rel).lower()
    p = rel.lower()
    if "prompt" in p:
        return "prompts"
    if "process" in p:
        return "process"
    if "report" in p or "review" in p or "qa" in n:
        return "reports"
    if "readme" in n:
        return "readme"
    if "brief" in p:
        return "briefs"
    if any(k in n for k in ["解说", "说明", "notes", "描述", "therapy"]):
        return "explainers"
    return "notes"


def md_tags(rel: str, kind: str, topic: str) -> list[str]:
    tags = {"doc", "markdown", kind, topic}
    tags.update(tokenize(os.path.basename(rel))[:8])
    return sorted(tags)


# ------------------------------------------------------------------ engine extension maps
# All derived from the formats registry (appendix B) — single source of truth;
# the old per-module literals drifted (29 exts "text but kind=other", A-1).

IMAGE_EXTS = formats.ext_set(lambda f: f.kind == "image")
ANIMATION_EXTS = formats.ext_set(lambda f: f.kind == "animation")
VECTOR_EXTS = formats.ext_set(lambda f: f.kind == "vector")
VIDEO_EXTS = formats.ext_set(lambda f: f.kind == "video")
CODE_EXTS = formats.ext_set(lambda f: f.kind == "code")
DOC_EXTS = formats.ext_set(lambda f: f.kind == "doc" and not f.ebook)
EBOOK_EXTS = formats.ext_set(lambda f: f.ebook)
FONT_EXTS = formats.ext_set(lambda f: f.kind == "font")
AUDIO_EXTS = formats.ext_set(lambda f: f.kind == "audio")
DATA_EXTS = formats.ext_set(lambda f: f.kind == "data")
ARCHIVE_EXTS = formats.ext_set(lambda f: f.kind == "archive")

KIND_BY_EXT = {e: f.kind for e, f in formats.FORMATS.items()}

ZH_DIRS = {"zh", "中文", "_zh", "_中文"}
TRANSLATION_SUFFIX_RE = re.compile(r"(__zh|_zh|\.zh)\.md$", re.I)
MANIM_RE = re.compile(r"(?m)^\s*(from\s+manim|import\s+manim)")
CHAPTER_RE = re.compile(r"(?i)^(?:\d{2}_|ch\d+|chapter[-_])")
VERSION_SUFFIX_RE = re.compile(
    r"(?:_v\d+|-v\d+|[\s_-]copy(?:\s*\d+)?|(?<![A-Za-z])(?:final|new|old|backup))+$",
    re.I,
)


def kind_for_ext(ext: str) -> str:
    return KIND_BY_EXT.get((ext or "").lower(), "other")


def strip_version_suffixes(stem: str) -> str:
    prev = None
    while prev != stem:
        prev = stem
        stem = VERSION_SUFFIX_RE.sub("", stem).strip(" _-")
    return stem


def category_for(root_name: str, relpath: str, ext: str, abspath: str | None = None):
    """(category, subtype) from book-dir conventions; extension fallbacks last.

    Order: manim render caches -> fig trees -> translations -> root ebooks ->
    fonts/music/soundfonts -> by-extension.
    """
    ext = (ext or "").lower()
    parts = relpath.split("/")
    base = parts[-1].lower()
    low = "/" + relpath.lower()

    # 1. manim render caches (the 7,109-mp4 mass)
    if "media/videos/" in low or "partial_movie_files/" in low:
        return "animations", "render"

    # 2. figure trees
    if any(p in ("fig", "figs") for p in parts[:-1]):
        if ext in VECTOR_EXTS:
            return "svg", "svg-diagram"
        if PREVIEW_RE.search(base):
            return "figures", "preview"
        if BOOK_RE.search(base):
            return "figures", "book-figure"
        return "figures", "figure"

    # 3. translations (zh dirs / _zh suffixes)
    if any(p in ZH_DIRS for p in parts[:-1]) or TRANSLATION_SUFFIX_RE.search(base):
        return "docs", "translation"

    # 4. root-level ebooks (loose books at corpus root)
    if ext in EBOOK_EXTS and len(parts) == 1:
        return "docs", "source-book"

    # 5. fonts / music / soundfonts
    if ext in FONT_EXTS or parts[0] == "fonts":
        return "fonts", "font"
    if ext == ".sf2" or parts[0] == "soundfonts":
        return "soundfonts", "sf2"
    if ext in (".mid", ".midi"):
        return "music", "midi"
    fmt = formats.get(ext)
    # A-3: the music/ dir convention applies to audio, live-coding music and
    # unknown extensions only — it used to swallow every ext under music/
    # (cover.jpg -> music/midi).
    if parts[0] == "music" and (fmt is None or fmt.kind == "audio"
                                or fmt.category == "music"):
        return "music", (fmt.subtype if fmt else None) or ext.lstrip(".") or "file"

    # 6. by extension
    if ext in EBOOK_EXTS:
        return "docs", "source-book"
    if ext in VECTOR_EXTS:
        return "svg", "svg-diagram"
    if ext in DOC_EXTS:
        return "docs", doc_kind(relpath)
    if ext == ".py":
        subtype = "python-script"
        if abspath:
            try:
                with open(abspath, encoding="utf-8", errors="ignore") as f:
                    head = f.read(20000)
            except OSError:
                head = ""
            if MANIM_RE.search(head):
                subtype = "manim-scene"
        return "code_examples", subtype
    if fmt and fmt.kind == "code":
        return (fmt.category or "code_examples"), fmt.subtype or ext.lstrip(".")
    if fmt and fmt.kind == "3d":
        return "3d", fmt.subtype or ext.lstrip(".")
    if ext in IMAGE_EXTS:
        return "images", "figure"
    if ext in ANIMATION_EXTS:
        return "images", "animation"
    if ext in VIDEO_EXTS:
        return "videos", ext.lstrip(".")
    if ext in AUDIO_EXTS:
        return "audio", ext.lstrip(".")
    if ext in DATA_EXTS:
        return "data", ext.lstrip(".")
    if ext in ARCHIVE_EXTS:
        return "archives", ext.lstrip(".")
    if fmt and fmt.subtype:  # registry fallback: never the bare ext (B.4 guard)
        return (fmt.category or "other"), fmt.subtype
    return "other", ext.lstrip(".") or "file"


def role_for_path(relpath: str) -> str:
    """work_parts role from book-dir conventions (relpath under the work dir)."""
    parts = relpath.split("/")
    base = parts[-1]
    bl = base.lower()
    ext = os.path.splitext(bl)[1]

    if "media/videos" in relpath or "partial_movie_files" in relpath:
        return "render"
    if any(p in ZH_DIRS for p in parts[:-1]) or TRANSLATION_SUFFIX_RE.search(bl):
        return "translation"
    if parts[0] in ("fig", "figs"):
        return "figure"
    if "draft" in bl:
        return "draft"
    if ext in EBOOK_EXTS and len(parts) == 1:
        return "source"
    if parts[0] == "scripts":
        return "supplement"
    if ext in (".md", ".txt", ".tex") and CHAPTER_RE.match(bl):
        return "original_md"
    return "supplement"


def project_for(root_name: str, relpath: str) -> str | None:
    """project facet: the top-level dir under the root, except when a
    fig/figs/anime marker comes first (then the prefix before it; ``None``
    when the marker is at the top). ``root_name`` is reserved for per-root
    overrides — currently unused (no root-name hardcoding)."""
    parts = relpath.split("/")
    if len(parts) == 1:
        return None
    for i, p in enumerate(parts[:-1]):
        pl = p.lower()
        if pl in ("fig", "figs", "anime", "anime2") or pl.startswith(("fig-", "fig_", "anime-", "anime_")):
            return project_slug("/".join(parts[:i])) if i > 0 else None
    return parts[0]