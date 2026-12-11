"""Locate ripgrep. The Mac app ships one; a dev tree may have its own."""
import os
import shutil
from functools import lru_cache


@lru_cache(maxsize=1)
def ripgrep_path() -> str:
    """Absolute path to rg, or "" when this machine has none."""
    pinned = (os.environ.get("SURGICALAI_RIPGREP") or "").strip()
    if pinned and os.access(pinned, os.X_OK):
        return pinned
    return shutil.which("rg") or ""
