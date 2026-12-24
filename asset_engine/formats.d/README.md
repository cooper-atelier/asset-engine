# formats.d — L2 drop-in formats

Drop a `*.py` file in this directory (or any directory listed in
`$AE_FORMATS_D`, colon-separated) and it is imported at engine startup.
A drop-in calls `formats.register(...)` / `formats.register_extractor(...)`
— nothing else:

```python
from asset_engine import formats

def my_extract(path: str) -> dict:      # PURE: read the file, return a dict
    with open(path, "rb") as f:
        head = f.read(64)
    return {"width": None, "text_body": head.decode("utf-8", "replace")}

formats.register_extractor("my_extract", my_extract)
formats.register([".xyz"], formats.Format(
    kind="3d", subtype="xyz", text=True, extractor="my_extract"))
```

Contract:

- extractor = pure `(abspath) -> dict`; may return any of
  `width`, `height`, `duration_ms`, `mime`, `format`, `text_body`.
  Read-only — never touches the DB or writes files.
- a module that fails at **import** time is skipped at load (isolated);
  an extractor that raises at **call** time is recorded as
  `meta.extract.error` on the asset (R6-3 — a file that parses but fails
  extraction is not `unreadable`; a clean re-run via
  `ae scan --reextract` clears the marker). Neither can corrupt the library.
- DB writes happen only in `extract.extract_asset`.
- backfill: existing assets are only extracted when new/changed — after
  adding a format, run `ae scan --reextract` (or touch the files).