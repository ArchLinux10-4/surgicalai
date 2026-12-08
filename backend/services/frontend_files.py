"""Serve the built frontend with cache headers that survive an app update.

Hashed files under /assets never change, so they cache well. Everything else
(index.html, favicons, logos, manifest.json) keeps its name across versions. A
response with no Cache-Control header gets a guessed freshness lifetime in the
browser, based on the file's age. Right after an update, the browser could then
reuse the old index.html and show the previous version's screen. no-cache makes
the browser check again each time. The check is cheap, and a changed file
replaces the old one at once.
"""
from pathlib import Path

from fastapi.responses import FileResponse

NO_CACHE = {"Cache-Control": "no-cache"}


def frontend_response(dist: Path, full_path: str) -> FileResponse:
    """The real file when it exists inside dist, otherwise index.html.

    resolve() plus the parent check stops a ../ path from leaving dist.
    """
    if full_path:
        candidate = (dist / full_path).resolve()
        dist_root = dist.resolve()
        if candidate.is_file() and dist_root in candidate.parents:
            return FileResponse(str(candidate), headers=NO_CACHE)
    return FileResponse(str(dist / "index.html"), headers=NO_CACHE)
