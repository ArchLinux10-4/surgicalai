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


def offline_browser_available() -> bool:
    """The offline agent browser needs the Mac app and the same setting. Never raises."""
    try:
        from services.inapp_browser_native import native
        if not native.bridge.connected:
            return False
    except Exception:
        return False
    return browser_agent_available()
