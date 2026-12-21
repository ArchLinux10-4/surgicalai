"""Re-judge an LLM-only QA block that depends on a sibling change (pure helpers + one async driver).

Log bd721882: QA judged `maybe_title_chat` before the file-level companions existed, saw
`CHAT_USER_COLUMN` "not defined anywhere in the visible code", and blocked it. The companion that
defines it was in the same batch. Only the sibling descriptions reached QA, never their text.

A change is rechecked once, and only when all hold: the block is LLM-only (never tsc or structural),
and a name its findings call undefined is defined by a sibling's new text. No such name, no recheck.
"""
from __future__ import annotations

import re

_BACKTICKED = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*)`")
_CONSTANT = re.compile(r"\b([A-Z][A-Z0-9_]{3,})\b")
MAX_SIBLING_CHARS = 6000
_FINDING_FIELDS = ("summary", "import_issues", "logic_errors", "type_errors", "downstream_risks", "plan_deviation")


def finding_text(qa: dict) -> str:
    parts = []
    for key in _FINDING_FIELDS:
        value = qa.get(key)
        for item in value if isinstance(value, list) else [value]:
            if item:
                parts.append(str(item))
    return "\n".join(parts)


def candidate_names(qa: dict) -> list:
    text = finding_text(qa)
    names = list(dict.fromkeys(_BACKTICKED.findall(text) + _CONSTANT.findall(text)))
    return [n for n in names if len(n) >= 3]


def _defines(name: str, text: str) -> bool:
    n = re.escape(name)
    return bool(re.search(
        rf"(?m)^\s*(?:export\s+)?(?:(?:async\s+)?def|class|const|let|var|function)\s+{n}\b|^\s*{n}\s*(?::[^=\n]+)?=", text))


def names_defined_by_siblings(qa: dict, sibling_text: str) -> list:
    """Names the findings mention that a sibling's new text defines."""
    return [n for n in candidate_names(qa) if _defines(n, sibling_text)]


def sibling_after_text(shells: list, idx: int) -> str:
    """New text of every other change in the same file (code and file-level companion ops)."""
    me = shells[idx]
    out = []
    for j, cs in enumerate(shells):
        if j == idx or cs.get("filename") != me.get("filename"):
            continue
        out.append(str(cs.get("new_code") or ""))
        for op in cs.get("_extra_ops") or []:
            out.append(str(op.get("replace") or ""))
    return "\n".join(out)


def sibling_diffs(shells: list, idx: int, limit: int = MAX_SIBLING_CHARS) -> str:
    """BEFORE/AFTER text of the other changes in the file, for the QA prompt."""
    me = shells[idx]
    blocks = []
    for j, cs in enumerate(shells):
        if j == idx or cs.get("filename") != me.get("filename"):
            continue
        sym = cs.get("symbol")
        blocks.append(
            f"[Sibling change {getattr(sym, 'name', '?')}: {cs.get('description') or ''}]\n"
            f"BEFORE:\n{getattr(sym, 'code', '') or ''}\nAFTER:\n{cs.get('new_code') or ''}")
        for op in cs.get("_extra_ops") or []:
            blocks.append(f"[Sibling file-level edit]\nBEFORE:\n{op.get('find') or ''}\nAFTER:\n{op.get('replace') or ''}")
    text = "\n\n".join(blocks)
    return text if len(text) <= limit else text[:limit] + "\n...[truncated]"


def recheck_eligible(qa: dict, shells: list, idx: int) -> list:
    """Names that justify a recheck; empty means leave the verdict alone."""
    if not isinstance(qa, dict) or qa.get("verdict") not in ("blocked", "warning"):
        return []
    if qa.get("machine_verified"):
        return []
    sources = set(qa.get("block_sources") or [])
    if sources - {"llm"}:
        return []
    return names_defined_by_siblings(qa, sibling_after_text(shells, idx))


async def recheck_composed(shells, qa_results, *, run_qa, dlog, **ctx) -> list:
    """Recheck each eligible change once. ``run_qa(cs, extra_context)`` returns a QA dict. Returns changed indexes."""
    changed = []
    for idx, qa in enumerate(qa_results):
        names = recheck_eligible(qa, shells, idx)
        if not names:
            continue
        try:
            fresh = await run_qa(shells[idx], sibling_diffs(shells, idx))
        except Exception as exc:  # never let the recheck break delivery
            from services.log_safe import exc_fields
            dlog("qa_recheck_composed_failed", filename=shells[idx].get("filename"),
                 symbol=getattr(shells[idx].get("symbol"), "name", ""), **exc_fields(exc), **ctx)
            continue
        old = (qa.get("verdict"), qa.get("qa_score"))
        new = (fresh.get("verdict"), fresh.get("qa_score"))
        dlog("qa_recheck_composed", filename=shells[idx].get("filename"),
             symbol=getattr(shells[idx].get("symbol"), "name", ""), names=names,
             old_verdict=old[0], old_score=old[1], new_verdict=new[0], new_score=new[1], **ctx)
        if fresh.get("verdict") in ("safe", "warning") and fresh.get("verdict") != "blocked":
            fresh = dict(fresh, recheck="composed", hard_blocked=False, block_sources=[], machine_verified=False)
            qa_results[idx] = fresh
            changed.append(idx)
    return changed
