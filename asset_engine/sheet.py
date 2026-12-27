"""``ae sheet`` — Pillow contact sheets (D4): the visual-selection surface.

No new dependency (Pillow is already required): thumbnails of the selected
assets in a grid, each cell labelled with asset_id + license + basename, so
ids go straight back into ``ae get`` / ``ae checkout``. Unreadable or
non-raster sources (svg, missing files) get a grey placeholder cell.
"""

from __future__ import annotations

import os
import sqlite3

RASTER_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff")
LABEL_H = 55          # px under each thumbnail (up to three text lines)
PLACEHOLDER = (58, 58, 62)


def _label_font():
    from PIL import ImageFont
    override = os.environ.get("AE_SHEET_FONT")
    if override:
        try:
            return ImageFont.truetype(os.path.expanduser(override), 13)
        except OSError as exc:
            raise ValueError(f"Cannot load AE_SHEET_FONT: {override}") from exc
    if os.name == "nt":
        for name in ("msyh.ttc", "simsun.ttc", "msgothic.ttc"):
            try:
                return ImageFont.truetype(os.path.join(os.environ.get("WINDIR", r"C:\Windows"),
                                                       "Fonts", name), 13)
            except OSError:
                continue
    return ImageFont.load_default(size=13)


def _fit_label(text, font, width):
    """Keep the filename suffix visible without crossing the cell boundary."""
    if font.getlength(text) <= width:
        return text
    for n in range(min(64, len(text) - 1), 0, -1):
        label = text[:n // 3] + "..." + text[-(n - n // 3):]
        if font.getlength(label) <= width:
            return label
    return ""


def make_sheet(items: list[dict], out_path: str, cols: int = 5,
               thumb: int = 256) -> dict:
    """items: [{asset_id, path, title, license}] (order preserved)."""
    from PIL import Image, ImageDraw

    if not items:
        raise ValueError("nothing to sheet")
    cols = max(1, min(cols, len(items)))
    rows = (len(items) + cols - 1) // cols
    cell_w, cell_h = thumb, thumb + LABEL_H
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (24, 24, 26))
    draw = ImageDraw.Draw(sheet)
    font = _label_font()
    skipped = 0
    for i, it in enumerate(items):
        cx, cy = (i % cols) * cell_w, (i // cols) * cell_h
        img = None
        path = it.get("path") or ""
        if path and os.path.splitext(path)[1].lower() in RASTER_EXTS:
            try:
                with Image.open(path) as im:
                    im = im.convert("RGB")
                    im.thumbnail((thumb, thumb))
                    img = im
            except (OSError, ValueError):
                img = None
        if img is None:
            skipped += 1
            box = Image.new("RGB", (thumb, thumb), PLACEHOLDER)
            draw.text((cx + 8, cy + thumb // 2 - 8), "no raster", fill=(150, 150, 155),
                      font=font)
            sheet.paste(box, (cx, cy))
        else:
            sheet.paste(img, (cx + (thumb - img.width) // 2, cy + (thumb - img.height) // 2))
        # labels: line 1 = #id + license, line 2 = title (basename),
        # line 3 (R18 P1, search rows only) = dims + why
        lic = (it.get("license") or "").strip()
        line1 = f"#{it['asset_id']}" + (f"  {lic}" if lic else "")
        line2 = (it.get("title") or os.path.basename(path) or "")
        extras = []
        if it.get("width") and it.get("height"):
            extras.append(f"{it['width']}x{it['height']}")
        if it.get("why"):
            extras.append(" ".join(it["why"][:3]))
        # R22 N2: folded rows say so on the face — "folded, not
        # vanished" has to hold at the LOOKING layer, not just JSON
        if it.get("also"):
            extras.append(f"+{len(it['also'])} also")
        draw.text((cx + 6, cy + thumb + 4), _fit_label(line1, font, thumb - 12), fill=(235, 235, 238), font=font)
        draw.text((cx + 6, cy + thumb + 21), _fit_label(line2, font, thumb - 12), fill=(160, 160, 168), font=font)
        if extras:
            draw.text((cx + 6, cy + thumb + 38), _fit_label(" · ".join(extras), font, thumb - 12), fill=(120, 130, 140), font=font)
    out_path = os.path.abspath(os.path.expanduser(out_path))
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    if os.path.splitext(out_path)[1].lower() in (".jpg", ".jpeg"):
        sheet.save(out_path, "JPEG", quality=88)
    else:
        sheet.save(out_path)
    return {"out": out_path, "cells": len(items), "cols": cols,
            "size": list(sheet.size), "placeholder_cells": skipped}


def items_from_rows(rows: list[dict], conn: sqlite3.Connection) -> list[dict]:
    """search rows -> sheet items (license from rights, title = basename;
    R18 P1: dims + why ride along for the third label line)."""
    items = []
    for r in rows:
        lic = conn.execute(
            "SELECT license FROM rights WHERE asset_id=?", (r["asset_id"],)
        ).fetchone()
        items.append({
            "asset_id": r["asset_id"],
            "path": r.get("path") or "",
            "title": os.path.basename(r.get("path") or "") or str(r["asset_id"]),
            "license": lic["license"] if lic else None,
            "width": r.get("width"), "height": r.get("height"),
            "why": r.get("why"),
            "also": r.get("also"),
        })
    return items