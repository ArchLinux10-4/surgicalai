"""AI rescue tier for failed surgical edits (v3.5).

When the deterministic apply ladder in surgical_editor exhausts every
strategy (line replace → relocation → SEARCH/REPLACE → anchor → hunk-split),
the change lands in `failed_changes` with a detailed reason. Instead of
dropping it on the floor, this module makes ONE disciplined last-ditch
attempt: it shows Claude the current file, the intended edit, and the exact
failure reason, and asks for a strict SEARCH/REPLACE pair against the
CURRENT file content.

Guardrails (deterministic validation — the model proposes, code disposes):
- The returned `search` string must appear EXACTLY ONCE in the current file.
- `search` must differ from `replace`.
- The file must not shrink more than 20% from a single rescue.
- Any parse/validation/API failure keeps the change failed, with the rescue
  outcome appended to the original reason. Never a silent drop.
"""

import json
import re
from typing import Optional

from services.model_context import (
    NEED_CONTEXT_RULES,
    budget_chars,
    fit,
    run_with_reads_sync,
)

def _rescue_model() -> str:
    from services.model_roles import model_for
    return model_for("edit_rescue")


RESCUE_MODEL = _rescue_model()
RESCUE_MAX_TOKENS = 8000           # replaces can be long — never starve the output
MAX_RESCUES_PER_BATCH = 5          # cost guard


def _file_budget() -> int:
    """Largest file shown whole; beyond this, a window around the best guess."""
    return budget_chars(RESCUE_MODEL, 0.6)


def _locate_window(file_content: str, change, size: int) -> tuple:
    """(excerpt, first line, last line) when the file is too large to send whole."""
    probe = ""
    sym = getattr(change, "symbol", None)
    if sym is not None:
        probe = getattr(sym, "name", "") or ""
    if not probe:
        oc = getattr(change, "original_code", "") or ""
        probe = oc.strip().splitlines()[0][:80] if oc.strip() else ""
    idx = file_content.find(probe) if probe else -1
    if idx < 0:
        # middle of the file as a fallback window
        idx = len(file_content) // 2
    start = max(0, idx - size // 2)
    end = min(len(file_content), idx + size // 2)
    start = file_content.rfind("\n", 0, start) + 1
    end = file_content.find("\n", end)
    end = len(file_content) if end < 0 else end
    first = file_content.count("\n", 0, start) + 1
    return file_content[start:end], first, first + file_content.count("\n", start, end)


def _build_prompt(file_path: str, file_content: str, change, reason: str) -> str:
    original_code = getattr(change, "original_code", "") or ""
    new_code = getattr(change, "new_code", "") or ""
    sym = getattr(change, "symbol", None)
    sym_name = (getattr(sym, "full_path", None) or getattr(sym, "name", "?")) if sym else "?"
    desc = getattr(change, "description", "") or ""

    budget = _file_budget()
    if len(file_content) > budget:
        shown, first, last = _locate_window(file_content, change, budget)
        total = file_content.count("\n") + 1
        file_note = (f"INCOMPLETE VIEW of the current file: only lines {first}-{last} of {total}. "
                     "Read the rest with need_context before deciding the code is missing")
    else:
        shown = file_content
        file_note = "FULL current content of the file"

    return f"""A surgical code edit failed to apply automatically. Your job is to rescue it.

FILE: {file_path}
TARGET SYMBOL: {sym_name}
EDIT INTENT: {desc or '(no description)'}

WHY THE AUTOMATIC APPLY FAILED (from the deterministic engine):
{reason}

THE EDIT AS ORIGINALLY GENERATED (may reference stale file content):
--- intended old code ---
{fit(original_code, label="the intended old code", budget=budget // 4)}
--- intended new code ---
{fit(new_code, label="the intended new code", budget=budget // 4)}

{file_note}:
<<<FILE
{shown}
FILE>>>

TASK: Determine whether this edit's INTENT can still be applied to the CURRENT
file above. The file may have drifted (other edits applied, lines moved,
whitespace changed) — that is usually why the engine failed.

Respond with ONLY a JSON object, no markdown fences, no prose:
{{
  "can_fix": true or false,
  "search": "exact text copied VERBATIM from the CURRENT file above (must be unique in the file — include enough surrounding lines to make it unambiguous)",
  "replace": "that same text with the intended edit applied",
  "explanation": "one sentence: what you did, or why it cannot be fixed"
}}

Rules:
- "search" MUST be an exact character-for-character substring of the current file. Copy it from the file content above — do not retype or reformat it.
- If the edit is ALREADY present in the current file (someone applied it another way), return can_fix=false with explanation "already applied".
- If the target code no longer exists or the intent no longer makes sense, return can_fix=false.
- Never invent code beyond the stated intent.
{NEED_CONTEXT_RULES}"""


def _parse_response(text: str) -> Optional[dict]:
    """Parse the model reply into a dict; tolerate accidental fences."""
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\n?", "", t)
        t = re.sub(r"\n?```$", "", t)
    try:
        obj = json.loads(t)
        return obj if isinstance(obj, dict) else None
    except Exception:
        # last resort: first {...} block
        m = re.search(r"\{.*\}", t, re.DOTALL)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


def rescue_failed_changes(
    file_path: str,
    file_content: str,
    all_changes: list,
    failed_changes: list,
    user_id: str = "",
    session_id: str = "",
    _client=None,  # test seam: pass a fake client with .messages.create
):
    """Attempt an AI rescue for each failed change.

    Returns (new_content, rescued: list[dict], still_failed: list[dict]).
    Every failed change ends up in exactly one of the two lists; still_failed
    entries keep the original reason plus the rescue outcome appended.
    """
    rescued: list = []
    still_failed: list = []

    if not failed_changes:
        return file_content, rescued, still_failed

    from services.usage_context import set_usage_context
    set_usage_context(session_id or "", user_id, purpose="rescue")

    # Resolve a client once. If no key is configured, report that honestly.
    client = _client
    if client is None:
        try:
            from services.pipeline import _get_anthropic_key
            from anthropic import Anthropic
            client = Anthropic(api_key=_get_anthropic_key(user_id or ""))
        except Exception as e:
            for f in failed_changes:
                f = dict(f)
                f["reason"] = f.get("reason", "") + f" | AI rescue unavailable: {e}"
                still_failed.append(f)
            return file_content, rescued, still_failed

    by_id = {getattr(c, "id", None): c for c in all_changes}
    content = file_content

    for i, f in enumerate(failed_changes):
        f = dict(f)
        if i >= MAX_RESCUES_PER_BATCH:
            f["reason"] = f.get("reason", "") + " | AI rescue skipped: batch rescue limit reached"
            still_failed.append(f)
            continue

        change = by_id.get(f.get("change_id"))
        if change is None:
            f["reason"] = f.get("reason", "") + " | AI rescue skipped: change object not found"
            still_failed.append(f)
            continue

        try:
            prompt = _build_prompt(file_path, content, change, f.get("reason", ""))
            stop = {}

            def _ask(user_str):
                resp = client.messages.create(
                    model=RESCUE_MODEL,
                    max_tokens=RESCUE_MAX_TOKENS,
                    messages=[{"role": "user", "content": user_str}],
                )
                stop["reason"] = getattr(resp, "stop_reason", None)
                return "".join(
                    getattr(b, "text", "") for b in resp.content
                    if getattr(b, "type", "") == "text"
                )

            text = run_with_reads_sync(
                _ask, prompt, sources={file_path: (None, {"content": content})},
                budget=_file_budget() // 4,
            )
            if stop.get("reason") == "max_tokens":
                f["reason"] = f.get("reason", "") + " | AI rescue failed: the reply was cut off"
                still_failed.append(f)
                continue
            parsed = _parse_response(text)

            if not parsed:
                f["reason"] = f.get("reason", "") + " | AI rescue failed: unparseable model response"
                still_failed.append(f)
                continue

            explanation = str(parsed.get("explanation", ""))[:300]

            if not parsed.get("can_fix"):
                f["reason"] = f.get("reason", "") + f" | AI rescue declined: {explanation or 'model reported not fixable'}"
                f["rescue_verdict"] = "declined"
                still_failed.append(f)
                continue

            search = parsed.get("search")
            replace = parsed.get("replace")
            if not isinstance(search, str) or not isinstance(replace, str) or not search:
                f["reason"] = f.get("reason", "") + " | AI rescue failed: missing search/replace in response"
                still_failed.append(f)
                continue
            if search == replace:
                f["reason"] = f.get("reason", "") + f" | AI rescue no-op: {explanation}"
                still_failed.append(f)
                continue

            occurrences = content.count(search)
            if occurrences != 1:
                f["reason"] = (
                    f.get("reason", "")
                    + f" | AI rescue rejected: proposed search text matched {occurrences} times (must be exactly 1)"
                )
                still_failed.append(f)
                continue

            candidate = content.replace(search, replace, 1)
            if len(candidate) < len(content) * 0.8:
                f["reason"] = f.get("reason", "") + " | AI rescue rejected: would shrink file >20%"
                still_failed.append(f)
                continue

            content = candidate
            rescued.append({
                "change_id": f.get("change_id"),
                "symbol": f.get("symbol"),
                "explanation": explanation or "AI-rescued via exact search/replace",
            })

        except Exception as e:
            f["reason"] = f.get("reason", "") + f" | AI rescue errored: {str(e)[:200]}"
            still_failed.append(f)

    try:
        from services.pipeline import _dlog
        _dlog("edit_rescue_summary", file=file_path,
              attempted=min(len(failed_changes), MAX_RESCUES_PER_BATCH),
              rescued=len(rescued), still_failed=len(still_failed))
    except Exception:
        pass

    return content, rescued, still_failed
