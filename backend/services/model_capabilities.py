"""Effort levels and defaults for every model we can send.

The file ``backend/data/model_capabilities.json`` is the source of truth.
Request code asks this module what to send; it does not keep its own lists.

``levels: null`` means the vendor docs are silent, so callers leave the request
alone. ``levels: []`` means the model has no effort parameter.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "data" / "model_capabilities.json"

LADDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
VALID_EFFORTS = LADDER
_PROVIDERS = {"anthropic", "openai", "xai"}
_THINKING = {"adaptive", "budget", "none"}
_ALIASES = {"gpt-5.6": "gpt-5.6-sol"}
_DATE_SUFFIX = re.compile(r"-(\d{4}-\d{2}-\d{2}|\d{8})$")


class CapabilityError(ValueError):
    pass


@lru_cache(maxsize=1)
def load() -> dict:
    with open(_PATH, encoding="utf-8") as fh:
        doc = json.load(fh)
    if doc.get("schema_version") != 1:
        raise CapabilityError(f"schema_version must be 1, got {doc.get('schema_version')!r}")
    models = doc.get("models")
    if not isinstance(models, dict) or not models:
        raise CapabilityError("models must be a non-empty object")
    for mid, row in models.items():
        _validate_row(mid, row)
    return doc


def _validate_row(mid: str, row: dict) -> None:
    if row.get("provider") not in _PROVIDERS:
        raise CapabilityError(f"{mid}: provider {row.get('provider')!r}")
    if row.get("thinking") not in _THINKING:
        raise CapabilityError(f"{mid}: thinking {row.get('thinking')!r}")
    effort = row.get("effort")
    if not isinstance(effort, dict):
        raise CapabilityError(f"{mid}: effort must be an object")
    levels = effort.get("levels", None)
    if levels is not None:
        if not isinstance(levels, list) or any(level not in LADDER for level in levels):
            raise CapabilityError(f"{mid}: levels {levels!r} are not on the ladder")
    for key in ("vendor_default", "app_default"):
        value = effort.get(key)
        if value is None:
            continue
        if value not in LADDER:
            raise CapabilityError(f"{mid}: {key} {value!r} is not an effort level")
        # A listed default must be a level the model accepts. levels=null means
        # the docs are silent, so a default there is not checked. app_default
        # may sit below the model's range: the request clamp snaps it (gpt-5.5-pro
        # is given "low" and sent as "medium").
        if key == "vendor_default" and isinstance(levels, list) and value not in levels:
            raise CapabilityError(f"{mid}: {key} {value!r} is not in {levels}")


def normalize_id(model: str) -> str:
    """Lowercase id, drop a ``:suffix``, apply aliases, strip a dated snapshot."""
    models = load()["models"]
    mid = (model or "").split(":")[0].strip().lower()
    mid = _ALIASES.get(mid, mid)
    if mid not in models:
        stripped = _DATE_SUFFIX.sub("", mid)
        if stripped != mid and stripped in models:
            mid = _ALIASES.get(stripped, stripped)
    return mid


def row_for(model: str) -> dict | None:
    return load()["models"].get(normalize_id(model))


def effort_levels(model: str) -> list[str]:
    row = row_for(model)
    if not row:
        return []
    levels = (row.get("effort") or {}).get("levels")
    if not levels:
        return []
    return list(levels)


def app_default_effort(model: str) -> str | None:
    row = row_for(model)
    if not row:
        return None
    return (row.get("effort") or {}).get("app_default")


def vendor_default_effort(model: str) -> str | None:
    row = row_for(model)
    if not row:
        return None
    return (row.get("effort") or {}).get("vendor_default")


def is_valid_effort(value: str) -> bool:
    return bool(value) and value.strip().lower() in VALID_EFFORTS


def clamp(model: str, level: str) -> str | None:
    """Nearest listed level for Claude and Grok. Ties go to the lower level.

    OpenAI keeps ``openai_model_caps.clamp_effort`` (ties go higher). A model
    with no level list returns ``level`` unchanged. An empty list returns None.
    """
    if not level:
        return level
    row = row_for(model)
    if row is None:
        return level
    levels = (row.get("effort") or {}).get("levels", None)
    if levels is None:
        return level
    if not levels:
        return None
    wanted = level.strip().lower()
    if wanted in levels:
        return wanted
    if wanted not in LADDER:
        return levels[0]
    pos = LADDER.index(wanted)
    return min(levels, key=lambda item: (abs(LADDER.index(item) - pos), LADDER.index(item)))


def user_effort_setting() -> str:
    """Saved effort, or "" when unset, invalid, or the database is unavailable."""
    try:
        from database import get_setting
        raw = str(get_setting("reasoning_effort", "") or "").strip().lower()
    except Exception:
        return ""
    return raw if raw in VALID_EFFORTS else ""


def claude_effort_kwargs(model: str, setting: str | None = None) -> dict:
    """``output_config`` for one Claude call. ``{}`` when this model has no effort."""
    if setting is None:
        setting = user_effort_setting()
    if not effort_levels(model):
        return {}
    chosen = clamp(model, setting) if setting else app_default_effort(model)
    if not chosen:
        return {}
    return {"output_config": {"effort": chosen}}


def grok_effort_kwargs(model: str, setting: str | None = None) -> dict:
    """``reasoning_effort`` for one Grok call. ``{}`` leaves the vendor default."""
    if setting is None:
        setting = user_effort_setting()
    if not effort_levels(model):
        return {}
    chosen = clamp(model, setting) if setting else app_default_effort(model)
    if not chosen:
        return {}
    return {"reasoning_effort": chosen}
