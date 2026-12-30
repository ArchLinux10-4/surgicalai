"""Offline requests stay on this Mac: a local Ollama URL and no Ollama cloud models."""
from __future__ import annotations

from urllib.parse import urlsplit

import httpx

_LOCAL_HOSTS = frozenset({"localhost", "::1", "0.0.0.0", "host.docker.internal"})
# (base url, model) pairs Ollama has confirmed run on this machine.
_checked_local: set[tuple[str, str]] = set()


def is_local_url(raw: str) -> bool:
    text = (raw or "").strip()
    if not text:
        return True
    if "://" not in text:
        text = "http://" + text
    host = (urlsplit(text).hostname or "").lower()
    if host in _LOCAL_HOSTS:
        return True
    parts = host.split(".")
    return len(parts) == 4 and parts[0] == "127" and all(p.isdigit() for p in parts)


def is_cloud_name(name: str) -> bool:
    """Ollama cloud models are tagged `name:cloud` or `name:120b-cloud`."""
    n = (name or "").strip().lower()
    tag = n.rsplit("/", 1)[-1]
    if ":" not in tag:
        return False
    tag = tag.split(":", 1)[1]
    return tag == "cloud" or tag.endswith("-cloud")


def is_remote_entry(entry: dict) -> bool:
    """An /api/tags or /api/show row that runs on another server."""
    return bool(entry.get("remote_host") or entry.get("remote_model"))


def local_model_names(rows) -> list[str]:
    """Names from /api/tags rows that run on this machine."""
    return [
        str(r.get("name", ""))
        for r in rows or []
        if not is_remote_entry(r) and not is_cloud_name(str(r.get("name", "")))
    ]


def _show(base: str, model: str) -> dict:
    with httpx.Client(timeout=5, trust_env=False) as client:
        r = client.post(f"{base.rstrip('/')}/api/show", json={"model": model})
        r.raise_for_status()
        data = r.json()
    return data if isinstance(data, dict) else {}


def refusal(raw_url: str, model: str = "", *, call_url: str = "", ask_server: bool = False) -> str:
    """Why this request must not be sent, or "" when it stays on this machine.

    ``raw_url`` is the saved setting. ``ask_server`` also asks Ollama (at
    ``call_url``, which differs inside Docker) whether the model is a cloud model
    under a local-looking name.
    """
    if not is_local_url(raw_url):
        return (
            "Offline mode only talks to Ollama on this Mac. "
            f"Change the Ollama server URL in Settings (it is {raw_url})."
        )
    if not model:
        return ""
    cloud = (
        f"`{model}` is an Ollama cloud model: it would send your files to a server. "
        "Pick a downloaded model."
    )
    if is_cloud_name(model):
        return cloud
    if not ask_server:
        return ""
    base = call_url or raw_url or "http://localhost:11434"
    key = (base, model)
    if key in _checked_local:
        return ""
    try:
        info = _show(base, model)
    except Exception:
        return ""  # not downloaded or not answering: the chat call reports that itself
    if is_remote_entry(info):
        return cloud
    _checked_local.add(key)
    return ""
