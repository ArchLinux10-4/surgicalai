"""OpenAI model capability table, transcribed from the official docs.

Why this exists: request shape differs per model and a wrong shape is a hard 400 for the user
("Function tools with reasoning_effort are not supported for gpt-5.6-luna in /v1/chat/completions").
Each field below comes from the model's page, https://platform.openai.com/docs/models/<id>, the
reasoning guide (https://platform.openai.com/docs/guides/reasoning), the GPT-6.2 guide
(https://platform.openai.com/docs/guides/latest-model), the function-calling guide and the
deprecations page (https://platform.openai.com/docs/deprecations). All checked 2026-12-07.
Effort levels are not stored here: they are filled from data/model_capabilities.json at import.

Rules of the road:
  * Never guess. A field the docs are silent on is ``None`` ("unknown, leave the request alone").
  * Pure data + tiny helpers, no imports from pipeline.py (no circular imports).
  * ``tests/test_openai_model_caps.py`` pins this table, and fails when the app can send a model id
    that has no entry here.

``tools_chat``:
  "yes"          function calling works on /v1/chat/completions at any reasoning effort
  "effort_none"  works on chat completions only with reasoning_effort == "none"; with effort set the
                 API 400s. Use /v1/responses (keeps reasoning) or force "none" when streaming
  "no"           chat completions does not support function calling at all; Responses API only
"""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, replace

DOCS_CHECKED = "2026-12-07"

LADDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# Effort tuples used to live here. They now come from data/model_capabilities.json
# (see _efforts_from_json, applied to CAPS at the bottom of this module).


@dataclass(frozen=True)
class Caps:
    efforts: tuple | None  # supported reasoning effort values; () = no reasoning param; None = docs silent
    chat: bool = True  # /v1/chat/completions supported at all
    tools_chat: str = "yes"  # "yes" | "effort_none" | "no"  (see module docstring)
    status: str = "ga"  # "ga" | "deprecated" | "shutdown" | "not_documented"
    shutdown: str = ""  # ISO date from the deprecations page ("" = none announced)
    note: str = ""


CAPS: dict[str, Caps] = {
    # --- GPT-6.3 ------------------------------------------------------------------------------
    "gpt-6.3-astra": Caps((), tools_chat="no", note="efforts low..max (docs list no none); reasoning guide: use Responses for function calling; checked 2026-12-15"),
    # --- GPT-6.2 ------------------------------------------------------------------------------
    "gpt-6.2-astra": Caps((), tools_chat="no", note="API rejects effort none; omit temperature/top_p; tools need Responses"),
    "gpt-6.2-sol": Caps((), tools_chat="no", note="API rejects effort none; omit temperature/top_p; tools need Responses"),
    # --- GPT-6.1 ------------------------------------------------------------------------------
    "gpt-6.1-sol": Caps((), tools_chat="no", note="no none/minimal, default medium; tools need Responses"),
    "gpt-6.1-terra": Caps((), tools_chat="no", note="tool calling requires the Responses API"),
    # --- GPT-6 --------------------------------------------------------------------------------
    "gpt-6-astra": Caps((), tools_chat="no", note="no none effort (HTTP 400); Chat Completions has no function calling"),
    "gpt-6-sol": Caps((), tools_chat="effort_none", note="Chat function calling only with reasoning_effort none"),
    "gpt-6-luna": Caps((), tools_chat="effort_none", note="Chat function calling only with reasoning_effort none"),
    # --- GPT-5.6 (`gpt-5.6` is an alias for Sol) ------------------------------------------------
    "gpt-5.6-sol": Caps((), tools_chat="effort_none"),
    "gpt-5.6-terra": Caps((), tools_chat="effort_none"),
    "gpt-5.6-luna": Caps((), tools_chat="effort_none", note="live 400 seen: function tools + reasoning_effort on chat completions"),
    # --- GPT-5.5 / 5.4 ------------------------------------------------------------------------
    "gpt-5.5": Caps((), tools_chat="effort_none", note="default medium; no max"),
    "gpt-5.5-pro": Caps(("medium", "high", "xhigh"), chat=False, tools_chat="no", note="Responses API only; default high"),
    "gpt-5.4": Caps((), tools_chat="effort_none"),
    "gpt-5.4-mini": Caps((), tools_chat="effort_none"),
    "gpt-5.4-nano": Caps((), tools_chat="effort_none", status="deprecated", shutdown="2027-04-01"),
    # --- GPT-5.2 / 5.1 / 5 --------------------------------------------------------------------
    "gpt-5.2": Caps(()),
    "gpt-5.2-pro": Caps(("medium", "high", "xhigh"), chat=False, tools_chat="no", note="Responses API only"),
    "gpt-5.1": Caps(("none", "low", "medium", "high"), status="deprecated", shutdown="2027-04-01"),
    "gpt-5.1-codex": Caps(None, chat=False, tools_chat="no", status="shutdown", shutdown="2026-07-23",
                          note="Responses API only"),
    "gpt-5": Caps(("minimal", "low", "medium", "high"), status="deprecated", shutdown="2026-12-11"),
    "gpt-5-mini": Caps(None, status="deprecated", shutdown="2026-12-11", note="effort levels not stated on its page"),
    "gpt-5-nano": Caps(None, status="deprecated", shutdown="2026-12-11", note="effort levels not stated on its page"),
    # ids the code references that have no model page (404) -> never invent a shape for them
    "gpt-5.3": Caps(None, status="not_documented", note="no model page (404)"),
    "gpt-5.1-mini": Caps(None, status="not_documented", note="no model page (404)"),
    # --- GPT-4.1 (no reasoning parameter) -----------------------------------------------------
    "gpt-4.1": Caps((), status="deprecated", shutdown="2027-01-14"),
    "gpt-4.1-mini": Caps((), status="deprecated", shutdown="2027-01-14"),
    # --- o-series -----------------------------------------------------------------------------
    "o3": Caps(None, status="deprecated", shutdown="2026-12-11", note="effort levels not stated on its page"),
    "o3-mini": Caps(None, status="shutdown", shutdown="2026-10-23"),
    "o4-mini": Caps(None, status="shutdown", shutdown="2026-10-23"),
    "o1": Caps(None, status="shutdown", shutdown="2026-10-23"),
    "o1-mini": Caps(None, status="shutdown", shutdown="2025-10-27"),
    "o1-preview": Caps(None, status="shutdown", shutdown="2025-07-28"),
}


def _efforts_from_json() -> None:
    """Replace the placeholder ``efforts`` with the JSON file. Raises if a row is missing."""
    from services.model_capabilities import row_for
    for mid in list(CAPS):
        row = row_for(mid)
        if row is None:
            raise ImportError(f"data/model_capabilities.json has no row for {mid}")
        levels = row["effort"]["levels"]
        CAPS[mid] = replace(CAPS[mid], efforts=None if levels is None else tuple(levels))


_efforts_from_json()

ALIASES = {"gpt-5.6": "gpt-5.6-sol"}

_DATE_SUFFIX = re.compile(r"-(\d{4}-\d{2}-\d{2}|\d{8})$")


def normalize_model(model: str) -> str:
    """Lowercase id without a ``:suffix``, with aliases and dated snapshots mapped to the base id.

    ``gpt-5.6`` -> ``gpt-5.6-sol``; ``gpt-5.5-2026-04-23`` -> ``gpt-5.5``. Unknown ids come back
    unchanged (lowercased), exactly like the previous ``model.split(":")[0].lower()``.
    """
    m = (model or "").split(":")[0].strip().lower()
    m = ALIASES.get(m, m)
    if m not in CAPS:
        stripped = _DATE_SUFFIX.sub("", m)
        if stripped != m:
            m = ALIASES.get(stripped, stripped)
    return m


def caps_for(model: str) -> Caps | None:
    return CAPS.get(normalize_model(model))


def tools_chat_policy(model: str) -> str:
    c = caps_for(model)
    return c.tools_chat if c else "yes"


def chat_supported(model: str) -> bool:
    c = caps_for(model)
    return c.chat if c else True


def responses_only_for_tools(model: str) -> bool:
    return tools_chat_policy(model) == "no"


def clamp_effort(model: str, effort: str | None) -> str | None:
    """Return an effort the model accepts.

    Unknown model or unknown effort set -> unchanged. A model without a reasoning parameter -> None
    (caller drops it). Otherwise the nearest supported value on LADDER; ties go to the higher one
    ("minimal" on a model with none/low -> low, "none" on a low..max model -> low, "max" on a model
    that tops out at xhigh -> xhigh).
    """
    if not effort:
        return effort
    c = caps_for(model)
    if c is None or c.efforts is None:
        return effort
    if not c.efforts:
        return None
    e = effort.strip().lower()
    if e in c.efforts:
        return e
    if e not in LADDER:
        return c.efforts[len(c.efforts) // 2]
    pos = LADDER.index(e)
    return min(c.efforts, key=lambda s: (abs(LADDER.index(s) - pos), -LADDER.index(s)))


def lifecycle_warnings(model_ids, today: _dt.date | None = None, within_days: int = 90) -> list[str]:
    """Human-readable warnings for ids that are shut down or will be within ``within_days``."""
    today = today or _dt.date.today()
    out: list[str] = []
    for mid in sorted({normalize_model(m) for m in model_ids if m}):
        c = CAPS.get(mid)
        if not c or not c.shutdown:
            continue
        try:
            end = _dt.date.fromisoformat(c.shutdown)
        except ValueError:
            continue
        days = (end - today).days
        if days < 0:
            out.append(f"{mid} was shut down on {c.shutdown}; requests will fail")
        elif days <= within_days:
            out.append(f"{mid} shuts down on {c.shutdown} ({days} days)")
    return out
