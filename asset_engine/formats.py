"""Declarative format registry (REVIEW appendix B) — the single source of
truth for "which extension is what".

One line per format. Every extension set in the engine derives from here:

- ``extract.py``: TEXT_EXTS / MARKUP_EXTS / extractor dispatch
- ``rules.py``: IMAGE/VIDEO/CODE/DOC/EBOOK/…/ARCHIVE_EXTS + KIND_BY_EXT
- ``near.py``: dHash candidates (``dhash=True``)

Adding a format = one ``register`` line (+ an extractor function if the
stdlib can compute something). Heavy formats (PDF/OCR/thumbnails) stay L0:
external tools produce products, they come back via ``ae annotate
--text-file`` / ``ae import`` / ``ae relate``. L2 drop-ins: ``formats.d/``
modules (package dir or ``$AE_FORMATS_D``) that call ``register`` and
``register_extractor`` — extractors are pure ``(abspath) -> dict``; a
broken module is skipped, DB writes only ever happen in ``extract_asset``.
"""

from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Format:
    kind: str                      # image|animation|vector|video|audio|code|doc|font|data|archive|3d
    subtype: str                   # declared — facet-filterable, never the bare ext
    category: str | None = None    # default category (dir conventions may override)
    text: bool = False             # body -> texts.body + FTS
    markup: bool = False           # strip tags before indexing
    dhash: bool = False            # report duplicates --near candidate
    render: bool = False           # generator/render container (optimize + relations rules)
    ebook: bool = False            # root-level source-book convention
    extractor: str | None = None   # key into extract.EXTRACTORS
    mime: str | None = None        # explicit mime override (mimetypes guesses wrong for .ts etc.)


FORMATS: dict[str, Format] = {}
EXTRACTORS: dict[str, Callable[[str], dict]] = {}


def register(exts, fmt: Format) -> None:
    for e in exts:
        e = e.lower()
        if not e.startswith("."):
            e = "." + e
        FORMATS[e] = fmt


def register_extractor(name: str, fn: Callable[[str], dict]) -> None:
    EXTRACTORS[name] = fn


def get(ext: str | None) -> Format | None:
    if not ext:
        return None
    e = ext.lower()
    if not e.startswith("."):
        e = "." + e
    return FORMATS.get(e)


def ext_set(pred) -> frozenset[str]:
    return frozenset(e for e, f in FORMATS.items() if pred(f))


# --------------------------------------------------------------- registrations

_RASTER = Format(kind="image", subtype="raster", dhash=True, extractor="pillow_image")
register([".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"], _RASTER)
register([".gif"], Format(kind="animation", subtype="animation", dhash=True, render=True,
                          extractor="pillow_image"))
register([".svg"], Format(kind="vector", subtype="svg", text=True, markup=True,
                          extractor="svg_dims"))

# video: mp4-family boxes parse; matroska/avi have no stdlib duration walk.
# R7-1: render=True stays on the ORIGINAL four render containers
# (.mp4/.mov/.gif/.webm) — the flag once covered the whole video group and
# silently widened RENDER_EXTS to 7 (.mkv/.avi/.m4v became render candidates
# in optimize/relations). Promoting one is a one-line flag change + the
# set assertion in tests/test_formats.py::test_render_exts_set.
register([".mp4", ".mov"], Format(kind="video", subtype="video", extractor="mp4_boxes",
                                  render=True))
register([".webm"], Format(kind="video", subtype="video", render=True))
register([".mkv", ".avi", ".m4v"], Format(kind="video", subtype="video"))

# audio
register([".mp3"], Format(kind="audio", subtype="mp3", extractor="mp3_frames"))
register([".wav"], Format(kind="audio", subtype="wav", extractor="wav_riff"))
register([".flac"], Format(kind="audio", subtype="flac", extractor="flac_streaminfo"))
register([".ogg"], Format(kind="audio", subtype="ogg", extractor="ogg_pages"))
register([".opus"], Format(kind="audio", subtype="opus", extractor="ogg_pages"))  # R8-1: ogg_duration_ms already handles OpusHead pre-skip
register([".mid", ".midi"], Format(kind="audio", category="music", subtype="midi",
                                   extractor="midi_smf"))
register([".sf2"], Format(kind="audio", subtype="soundfont"))
register([".m4a", ".m4b"], Format(kind="audio", subtype="m4a", extractor="mp4_boxes"))
register([".aac"], Format(kind="audio", subtype="aac"))

# code — languages (code formats are text: bodies index with identifier splits)
register([".py"], Format(kind="code", subtype="python-script", text=True))
register([".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte"],
         Format(kind="code", subtype="javascript", text=True))
register([".css", ".scss", ".sass"], Format(kind="code", subtype="stylesheet", text=True))
register([".sh", ".bash", ".zsh"], Format(kind="code", subtype="shell", text=True))
register([".c", ".cc", ".h", ".cpp", ".hpp"], Format(kind="code", subtype="c-family", text=True))
register([".java", ".kt"], Format(kind="code", subtype="jvm", text=True))
register([".rb"], Format(kind="code", subtype="ruby", text=True))
register([".php"], Format(kind="code", subtype="php", text=True))
register([".sql"], Format(kind="code", subtype="sql", text=True))
register([".go"], Format(kind="code", subtype="go", text=True))
register([".rs"], Format(kind="code", subtype="rust", text=True))
register([".swift"], Format(kind="code", subtype="swift", text=True))
register([".lua"], Format(kind="code", subtype="lua", text=True))
register([".r"], Format(kind="code", subtype="r", text=True))
register([".jl"], Format(kind="code", subtype="julia", text=True))
register([".dart"], Format(kind="code", subtype="dart", text=True))
register([".pl"], Format(kind="code", subtype="perl", text=True))
register([".toml", ".ini", ".cfg", ".conf"], Format(kind="code", subtype="config", text=True))
# code — shaders (A-4)
register([".glsl", ".vert", ".frag", ".geom", ".comp", ".tesc", ".tese",
          ".wgsl", ".hlsl", ".metal"], Format(kind="code", subtype="shader", text=True))
# code — live-coding music (A-7)
register([".strudel"], Format(kind="code", category="music", subtype="strudel", text=True))
register([".tidal"], Format(kind="code", category="music", subtype="tidal", text=True))
register([".scd", ".ck", ".csd"], Format(kind="code", category="music",
                                         subtype="supercollider", text=True))
# code — notebooks (A-2: body comes from the cells extractor) and conlang
register([".ipynb"], Format(kind="code", subtype="notebook", extractor="ipynb_cells"))
register([".conlang"], Format(kind="code", subtype="conlang", text=True))

# doc / ebook
register([".md"], Format(kind="doc", subtype="markdown", text=True))
register([".txt"], Format(kind="doc", subtype="text", text=True))
register([".tex"], Format(kind="doc", subtype="latex", text=True))
register([".rst"], Format(kind="doc", subtype="rst"))
register([".rtf"], Format(kind="doc", subtype="rtf"))
register([".html", ".htm"], Format(kind="doc", subtype="html", text=True, markup=True))
register([".pdf", ".epub", ".djvu"], Format(kind="doc", subtype="ebook", ebook=True))

# font
register([".ttf", ".otf", ".woff", ".woff2"], Format(kind="font", subtype="font"))

# data
register([".json"], Format(kind="data", subtype="json", text=True))
register([".yaml", ".yml"], Format(kind="data", subtype="yaml", text=True))  # R6-5
register([".csv"], Format(kind="data", subtype="csv", text=True))
register([".tsv"], Format(kind="data", subtype="tsv"))
register([".log"], Format(kind="data", subtype="log", text=True))
register([".npz"], Format(kind="data", subtype="npz"))
register([".xml"], Format(kind="data", subtype="xml", text=True))

# archive
register([".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"],
         Format(kind="archive", subtype="archive"))

# 3d (A-5/A-8): .gltf/.obj are text (node/mesh names index); binaries don't
register([".gltf"], Format(kind="3d", subtype="gltf", text=True, mime="model/gltf+json"))
register([".glb"], Format(kind="3d", subtype="glb", mime="model/gltf-binary"))
register([".obj"], Format(kind="3d", subtype="obj", text=True, mime="text/plain"))
register([".fbx"], Format(kind="3d", subtype="fbx"))
register([".stl"], Format(kind="3d", subtype="stl"))
register([".usdz"], Format(kind="3d", subtype="usdz"))

# Containers the optimize/relations generator rules treat as renders
# (C.2: single source — was a duplicated tuple in optimize.py + relations.py;
# adding a render format now touches this file only). Sorted tuple because
# SQL parameter binding needs a sequence (same shape as near.IMAGE_EXTS).
RENDER_EXTS = tuple(sorted(ext_set(lambda f: f.render)))

# mime overrides mimetypes guesses wrong (A-8): .ts -> video/mp2t etc.
MIME_OVERRIDES = {".ts": "text/plain", ".tsx": "text/plain"}


# --------------------------------------------------------------- L2 drop-ins

def load_dropins() -> list[str]:
    """Import ``formats.d/*.py`` from the package dir and every directory in
    ``$AE_FORMATS_D``. Drop-ins call ``register`` / ``register_extractor``;
    a broken module is skipped (isolation boundary — extractors are pure
    file readers, never DB writers)."""
    loaded: list[str] = []
    dirs = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "formats.d")]
    env = os.environ.get("AE_FORMATS_D")
    if env:
        dirs.extend(p for p in env.split(os.pathsep) if p)
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".py") or fn.startswith("_"):
                continue
            path = os.path.join(d, fn)
            try:
                spec = importlib.util.spec_from_file_location(
                    f"asset_engine.formats_dropins.{fn[:-3]}", path)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                loaded.append(fn)
            except Exception:
                continue  # bad drop-in cannot corrupt the library
    return loaded


DROPINS_LOADED = load_dropins()