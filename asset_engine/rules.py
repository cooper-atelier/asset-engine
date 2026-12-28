"""Default classification rules: topics, doc kinds, book-dir conventions.

The rule sets (``TOPIC_RULES``, doc-kind heuristics, subtype rules,
book-dir regexes) are a **starter kit ported from the author's curation
pipeline** — keyword lists tuned to a large Chinese/English math-art corpus.
Edit them to fit your corpus; nothing here is path- or root-name-specific
except the generic book-dir conventions (``fig/``, ``media/videos/``,
``partial_movie_files/``, ``zh/``) used for category/role inference.
(C.1: the never-called starter residues — ``parse_rel``,
``normalize_license``, ``md_tags``, ``tokenize``/``STOP_TOKENS``,
``TOPIC_STYLES`` — are gone; the AST guard in ``tests/test_dead_names.py``
keeps the file honest.)

``category_for`` decides from the path alone; the caller (classify.py)
NULL-fills, so adopted facets always win.
"""

from __future__ import annotations

import json
import os
import re

from . import formats

# ------------------------------------------------------------------ topic rules (ported verbatim)

TOPIC_RULES = [
    ("astronomy", r"astronom|ptolemy|almagest|行间读天|astrolog|天遇|kepler|tycho|galileo|copernic|天文"),
    ("theology_mysticism", r"theolog|神学|mystic|神秘|kabbal|hermetic|circles of power|miracles|religio|gnostic|alchem|aquinas|augustine|divine|angel|the eye of the master|eye-of-the-master|共济会|freemason"),
    ("sacred_geometry", r"sacred|神圣几何|starcut|timaeus|蒂迈欧|golden_ratio|golden ratio|seed_of_life|seed to yinyang|yinyang|vesica|形式的宇宙|形体与图|sacred_geometry"),
    ("probability_stats", r"probabilit|statistic|chance|clt|central.limit|pearson|quetelet|lutzen|distribution|stochastic|随机|概率|统计"),
    ("physics", r"qed|quantum|effective theories|renormal|重整化|wick|hamilton|哈密尔顿|虚功|virtual.work|statics|mechanic|可畏的对称|einstein|thermo|heat|normal_ordering|field theory|gauge|relativity|cosmolog|maxwell|electromagnet|physics|物理|场论|力学|Dim Paradise"),
    ("computing", r"metainterface|galloway|protocol|network|computation|algorithm|turing|cyber|计算|算法"),
    ("analysis_dynamics", r"complex.analysis|complex.dynamics|functional.analysis|asymptotic|calculus|differential|dynamics|laplace|fourier|hypergeom|超几何|gamma|liouville|special.functions|wallis|de bruijn|approx|variation|算子|operator|infinite_determinant|green_|fredholm|rkhs|kernel|boundary|elliptic|riemann|analytic|分析|微积分|变分|When Least Is Best|Goldstine|鞍点"),
    ("geometry", r"geometry|polytope|polyhedr|coxeter|hilbert|fourth.dimension|fourth_dimension|第四维|topolog|lattice|torus|spherical|triangulation|graph.theory|graphtheory|euler.s.gem|eulers.gem|形体与图|椭圆|ellipse|conic|projective|isometric|几何|拓扑|多面体|synergetics|fuller|symmetry|对称|loom|Klein|trees"),
    ("history_culture", r"history|polity|france|flatland|平面国|Cube|kircher|文化|历史"),
    ("math", r"is maths real|euler|prime|素数|galois|abel|algebra|group|number.theory|mathemat|math|symmetry|theoretical|数论|代数|数学|hidden-harmony|equation_unsolved|Platos-Ghost|Leibniz-in-Paris|Hoene_Wronski"),
    ("art_architecture", r"architect|art|painting|gothic|eye.of.the.master|image|视觉|艺术|建筑"),
]
TOPIC_RULES = [(t, re.compile(p, re.I)) for t, p in TOPIC_RULES]

BOOK_RE = re.compile(
    r"(?ix)(fig|figure|plate|^img[_-]?\d|^image[_-]?\d|^i_\d|_epub_|^p\d+|[-_/]p\d+"
    r"|^pg\d+|^art_p|^[ef]\d{3,}|^iv\d+|^chap|_p\d+_fig|^\d{2}_p\d+|^\d{3,}"
    r"|^hilbert-fig|^polyhedrists-|^cover|^-fig\d|_fig\d"
    r"|^figure[-_]|^plate[-_]|^chart[-_]|^graph[-_]|^ch\d+[-_])"
)
PREVIEW_RE = re.compile(
    r"(?i)(preview|contact|screenshot|pasted|untitled|placeholder|overview|final[-_]?act)"
)


def project_slug(key: str) -> str:
    s = key.replace("/", "__").replace("\\", "__")
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_.\-]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "root"


# ------------------------------------------------------------------ docs (ported)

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


# ------------------------------------------------------------------ synonym table (--expand)
# Editable CN/EN starter kit: search --expand ORs each query term against
# its alias targets (tag_aliases) + these synonyms, bidirectionally. Keep
# it small and corpus-shaped — this is a bridge for the common creative
# queries, not a thesaurus.
SYNONYMS: dict[str, list[str]] = {
    "校徽": ["coat of arms", "arms", "crest", "shield", "emblem", "seal"],
    "印章": ["seal", "matrix", "bulla", "sigil", "stamp"],
    "玫瑰窗": ["rose window", "rose-window"],
    "手抄本": ["manuscript", "codex", "illuminated"],
    "大学": ["university", "studium", "college"],
    "教堂": ["cathedral", "church", "abbey"],
    "修道院": ["abbey", "monastery", "cloister"],
    "巴黎": ["paris"],
    "博洛尼亚": ["bologna"],
    "国王": ["king", "royal"],
    "学位": ["degree", "diploma"],
    "公司": ["company", "corporation"],
    "法人": ["corporation", "juridical", "legal entity"],
    "行会": ["guild", "fraternity", "company"],
    "哥特": ["gothic"],
    "中世纪": ["medieval", "middle ages"],
    "蜡封": ["wax seal", "seal"],
    "契约": ["contract", "deed", "charter"],
    "石头": ["stone", "rock"],
    "拱顶": ["vault", "arch"],
    "羊皮纸": ["parchment", "vellum"],
    "泥金装饰": ["illuminated", "illumination"],
    # The starter is a floor, not a ceiling: terms that come back empty
    # are coverage gaps to bridge here or via
    # ~/.config/asset-engine/synonyms.json / `ae tag alias add`
    "七艺": ["seven arts", "liberal arts", "trivium", "quadrivium"],
    "universitas": ["university", "studium", "college"],
    "lecture": ["classroom", "lecturer", "teaching", "school"],
    "课堂": ["classroom", "lecture", "teaching"],
    "map": ["plan", "mappa", "carte"],
    "地图": ["map", "plan", "mappa"],
    "Abelard": ["阿贝拉尔", "eloise", "sic et non"],
    "bull": ["bulla", "seal", "papal"],
    "school": ["scola", "schola", "academy"],
    # Scolastic/studentes measured 0 hits against a real corpus
    # (ae report synonyms lists the dead); the plural stem rule covers
    # students -> student (991 hits)
    "student": ["scholastic", "scholastica", "scholar"],
    "巴黎圣母院": ["notre dame", "cathedral"],
}


def config_dir() -> str:
    """XDG_CONFIG_HOME first — tests/containers/CI can isolate
    the config (and synonyms) without touching the real $HOME."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config")
    return os.path.join(base, "asset-engine")


def synonyms() -> dict[str, list[str]]:
    """SYNONYMS merged with <config_dir>/synonyms.json (agent
    feedback ③: the 22-pair starter is a floor, not a ceiling). Same
    shape — term -> [synonyms]; user entries extend (never replace) the
    built-ins. `ae tag alias add` is the per-tag alternative. Broken or
    missing files degrade to the built-ins."""
    merged = {k: list(v) for k, v in SYNONYMS.items()}
    path = os.path.join(config_dir(), "synonyms.json")
    try:
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
    except (OSError, ValueError):
        return merged
    if isinstance(user, dict):
        for k, vs in user.items():
            if isinstance(k, str) and isinstance(vs, list):
                merged.setdefault(k, []).extend(
                    str(v) for v in vs if isinstance(v, str))
    return merged


# ------------------------------------------------------------------ profile (profile.toml)
# The corpus-shaped rule sets (TOPIC_RULES's 行间读天/Platos-Ghost, the
# fig/zh/media dir conventions, the hero kinds) ship as the DEFAULT
# profile; a profile.toml EXTENDS them (never replaces — the built-ins
# keep priority). Selected by --profile or AE_PROFILE, resolved once at
# startup. Schema errors carry the file and the line tomllib reports.

_PROFILE_PATH: str | None = None
_PROFILE: dict | None = None
_TOPIC_RULES_CACHE: list | None = None
_PROFILE_SOURCE: str | None = None


def set_profile(path: str | None, source: str = "AE_PROFILE") -> None:
    """Point the rule sets at a profile.toml (None = built-ins only).
    Resets the caches — called once per process (cli main / MCP).
    `source` labels where the path came from, for `ae doctor`."""
    global _PROFILE_PATH, _PROFILE, _TOPIC_RULES_CACHE, _PROFILE_SOURCE
    _PROFILE_PATH = path or None
    _PROFILE_SOURCE = source if path else None
    _PROFILE = None
    _TOPIC_RULES_CACHE = None


def profile_source() -> str | None:
    return _PROFILE_SOURCE


def profile_path() -> str | None:
    return _PROFILE_PATH


def profile() -> dict:
    """The loaded profile (cached; {} without a profile file).
    Sections: [topics] name = regex-or-keyword-list, [dirs] name =
    [dir-names…], [hero] kinds = [kind…]."""
    global _PROFILE
    if _PROFILE is not None:
        return _PROFILE
    if not _PROFILE_PATH:
        _PROFILE = {}
        return _PROFILE
    import tomllib
    p = os.path.expanduser(_PROFILE_PATH)
    if not os.path.exists(p):
        raise ValueError(f"profile: {p} does not exist")
    try:
        with open(p, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"profile {p}: {e}") from e
    except OSError as e:
        raise ValueError(f"profile {p}: {e}") from e
    _validate_profile(p, data)
    _PROFILE = data
    return data


def _validate_profile(p: str, data: dict) -> None:
    allowed = {"topics", "dirs", "hero"}
    for k in data:
        if k not in allowed:
            raise ValueError(
                f"profile {p}: unknown section [{k}] "
                f"(known: {', '.join(sorted(allowed))})")
    topics = data.get("topics", {})
    if not isinstance(topics, dict):
        raise ValueError(f"profile {p}: [topics] must be a table of "
                         f"name = pattern")
    for k, v in topics.items():
        if isinstance(v, str):
            continue
        if isinstance(v, list) and all(isinstance(x, str) for x in v):
            continue
        raise ValueError(f"profile {p}: [topics] {k!r} must be a regex "
                         f"string or a list of strings")
    dirs = data.get("dirs", {})
    if not isinstance(dirs, dict):
        raise ValueError(f"profile {p}: [dirs] must be a table of "
                         f"name = [dir-names]")
    for k, v in dirs.items():
        if not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            raise ValueError(f"profile {p}: [dirs] {k!r} must be a list "
                             f"of directory names")
    hero = data.get("hero", {})
    if not isinstance(hero, dict):
        raise ValueError(f"profile {p}: [hero] must be a table")
    kinds = hero.get("kinds", [])
    if not (isinstance(kinds, list) and all(isinstance(x, str) for x in kinds)):
        raise ValueError(f"profile {p}: [hero] kinds must be a list")


def topic_rules() -> list:
    """Built-in TOPIC_RULES + the profile's [topics] appended (a
    profile topic fires only when no built-in matched). Cached."""
    global _TOPIC_RULES_CACHE
    if _TOPIC_RULES_CACHE is None:
        merged = list(TOPIC_RULES)
        for name, val in profile().get("topics", {}).items():
            pat = val if isinstance(val, str) else "|".join(
                re.escape(x) for x in val)
            merged.append((name, re.compile(pat, re.I)))
        _TOPIC_RULES_CACHE = merged
    return _TOPIC_RULES_CACHE


def classify_topic(rel: str) -> str:
    for topic, rx in topic_rules():
        if rx.search(rel):
            return topic
    return "other"


def _merge_dirs(builtin: tuple | set, key: str) -> tuple:
    extra = profile().get("dirs", {}).get(key, [])
    return tuple(dict.fromkeys(list(builtin) + [str(x) for x in extra]))


def render_dirs() -> tuple:
    return _merge_dirs(("media/videos/", "partial_movie_files/"), "render")


def figure_dirs() -> tuple:
    return _merge_dirs(("fig", "figs"), "figures")


def zh_dirs() -> tuple:
    return _merge_dirs(tuple(sorted(ZH_DIRS)), "translation")


def hero_kinds() -> tuple:
    """The hero preset kinds — built-ins + the profile's [hero]."""
    extra = profile().get("hero", {}).get("kinds", [])
    return tuple(dict.fromkeys(
        list(("photo", "plate", "vector")) + [str(x) for x in extra]))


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
    if any(d in low for d in render_dirs()):
        return "animations", "render"

    # 2. figure trees
    if any(p in figure_dirs() for p in parts[:-1]):
        if ext in VECTOR_EXTS:
            return "svg", "svg-diagram"
        if PREVIEW_RE.search(base):
            return "figures", "preview"
        if BOOK_RE.search(base):
            return "figures", "book-figure"
        return "figures", "figure"

    # 3. translations (zh dirs / _zh suffixes)
    if any(p in zh_dirs() for p in parts[:-1]) or TRANSLATION_SUFFIX_RE.search(base):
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