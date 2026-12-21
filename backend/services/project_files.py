"""Does a relative import point at a real file in the user's open folder? (preflight oracle)

Preflight sees only the files the session holds. An import of a project file that was never
staged looked "unresolved" and blocked a correct edit (log f6f979e0). This answers from disk:
True (found), False (definitely missing) or None (cannot tell: hosted, Postgres, no folder).
Only False blocks; None stays advisory.
"""
from __future__ import annotations

import posixpath
from typing import Callable, Optional

_EXTS = [".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs", ".json", ".css"]
_INDEX = ["index.tsx", "index.ts", "index.jsx", "index.js"]


def candidates(importer: str, spec: str) -> list:
    """Relative paths an import specifier can mean (mirrors FileIndex.resolve for relative specs)."""
    base = posixpath.normpath(posixpath.join(posixpath.dirname(importer.replace("\\", "/")), spec))
    out = [base] + [base + ext for ext in _EXTS] + [base + "/" + name for name in _INDEX]
    return [c for c in out if not c.startswith("../")]


def project_file_oracle(session_id: str) -> Optional[Callable[[str, str], Optional[bool]]]:
    """A ``(importer, spec) -> bool | None`` for this session, or None when it cannot answer."""
    try:
        from services.repo_tools import session_repo
        repo = session_repo(session_id) if session_id else None
        root = (repo or {}).get("root_path") or ""
    except Exception:
        return None
    if not root:
        return None

    def has_file(importer: str, spec: str) -> Optional[bool]:
        import os
        try:
            from services.repositories import resolve_inside
            for rel in candidates(importer, spec):
                try:
                    path = resolve_inside(root, rel)
                except Exception:
                    return None  # outside the folder or invalid: do not guess
                if os.path.isfile(str(path)):
                    return True
            return False
        except Exception:
            return None

    return has_file
