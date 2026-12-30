"""Tell the desktop shell when offline mode is on.

The shell reads `<state dir>/offline-mode` and skips its timed update check.
Help, Check for Updates still works.
"""
from __future__ import annotations

FLAG_NAME = "offline-mode"
OFFLINE_KEYS = frozenset({"ollama_enabled", "architect_model"})


def sync_offline_flag() -> None:
    """Write or remove the flag to match the saved settings. Never raises."""
    try:
        import database

        if database.USE_POSTGRES:
            return
        path = database.DB_DIR / FLAG_NAME
        offline = (
            database.get_setting("ollama_enabled", "false") == "true"
            or database.get_setting("architect_model", "").startswith("ollama:")
        )
        if offline:
            path.write_text("1\n", encoding="utf-8")
        else:
            path.unlink(missing_ok=True)
    except Exception:
        pass
