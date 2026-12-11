"""Is the use_browser tool offered right now? Off unless the user turned it on."""
from .constants import SETTING


def browser_agent_available(user_id: str = "", model: str = "") -> bool:
    """Never raises. False on hosted, for Ollama, and when the setting is not true."""
    del user_id
    if str(model or "").strip().lower().startswith("ollama"):
        return False
    try:
        from services.inapp_browser import browser_enabled
        if not browser_enabled():
            return False
        from database import get_setting
        return str(get_setting(SETTING, "false")).strip().lower() in ("1", "true", "yes", "on")
    except Exception:
        return False
