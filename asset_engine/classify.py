"""Facet classification for scanned assets.

Fills category/kind/subtype/topic/project with COALESCE (NULL-fill only), so
manifest-adopted facets (which overwrite) always win over path rules.
"""

from __future__ import annotations

import os
import sqlite3

from . import rules


def classify_asset(conn: sqlite3.Connection, asset_id: int, root_name: str,
                   relpath: str, abspath: str | None = None) -> None:
    ext = os.path.splitext(relpath)[1].lower()
    kind = rules.kind_for_ext(ext)
    category, subtype = rules.category_for(root_name, relpath, ext, abspath)
    topic = rules.classify_topic(relpath)
    project = rules.project_for(root_name, relpath)
    conn.execute(
        """UPDATE assets SET category=COALESCE(category, ?), kind=COALESCE(kind, ?),
                subtype=COALESCE(subtype, ?), topic=COALESCE(topic, ?),
                project=COALESCE(project, ?)
           WHERE asset_id=?""",
        (category, kind, subtype, topic, project, asset_id),
    )