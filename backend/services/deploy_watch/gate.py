"""Is watch_deploy offered? Online models only. Tokens are checked when it runs."""


def deploy_watch_available(user_id: str = "", model: str = "") -> bool:
    """True for every online model. False for Ollama and the offline path.

    A missing Vercel or Railway token does not hide the tool. The call returns
    a Settings note instead, so the agent can tell the user it is not set up.
    """
    del user_id
    name = str(model or "").strip().lower()
    if not name or name.startswith("ollama"):
        return False
    return True
