"""Is screenshot_app offered right now? On for hosted and local; off for Ollama."""


def screenshot_app_available(user_id: str = "", model: str = "") -> bool:
    """Never raises. False for Ollama (no reliable vision loop)."""
    del user_id
    if str(model or "").strip().lower().startswith("ollama"):
        return False
    return True
