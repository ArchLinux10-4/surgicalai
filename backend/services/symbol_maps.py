"""Keep the symbol map table in step with the files in the session.

The edit pipeline builds `symbol_maps_by_name` once, from the files the chat
started with. A file added later, such as one read from the open folder, got
content but no map, so every edit to it was dropped as "file_not_parseable".
`ensure_symbol_maps` fills the gap for any file that has content but no map.
"""
from __future__ import annotations

_NON_CODE = ("image", "pdf", "csv", "excel", "text")


def ensure_symbol_maps(session_files, symbol_maps_by_name: dict, parse) -> list:
    """Add a map for every session file that lacks one. Returns the names added.

    `parse(content, filename)` is the symbol parser. A file that already has a
    map is left alone, so edits applied earlier in the turn are not undone.
    """
    added = []
    for sf in session_files or []:
        name = sf.get("filename")
        if not name:
            continue
        current = symbol_maps_by_name.get(name)
        if current is not None and current[0]:
            continue
        if (sf.get("file_type") or "code") in _NON_CODE:
            symbol_maps_by_name.setdefault(name, (None, sf))
            continue
        content = sf.get("content") or ""
        if not content:
            continue
        try:
            symbol_maps_by_name[name] = (parse(content, name), sf)
            added.append(name)
        except Exception:
            symbol_maps_by_name[name] = (None, sf)
    return added
