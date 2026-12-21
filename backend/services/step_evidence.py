"""Mechanical proof that a plan step's requirements already exist in the file (pure).

The model's claim ("already implemented") is never evidence. Each requirement
must quote lines, and the quote must occur inside the stated line range of the
CURRENT file text, whitespace-normalized. Identity edits (old_code == new_code)
become a single requirement quoting ``old_code``, so they cannot satisfy a
multi-part step alone.
"""
from __future__ import annotations

import re
from typing import Optional

_WS = re.compile(r"\s+")
MIN_QUOTE_CHARS = 8


def _norm(text: str) -> str:
    return _WS.sub(" ", text or "").strip()


def identity_outcome(parsed: dict) -> dict:
    """Wrap an identity edit (old_code == new_code) as a one-requirement outcome."""
    return {
        "kind": "already_satisfied",
        "filename": str(parsed.get("filename") or ""),
        "symbol": str(parsed.get("symbol") or ""),
        "description": str(parsed.get("description") or "")[:500],
        "requirements": [{
            "text": str(parsed.get("description") or "the step")[:200],
            "evidence": {"start_line": None, "end_line": None, "quote": str(parsed.get("old_code") or "")},
        }],
        "identity": True,
    }


def verify_existing(outcome: dict, step_text: str, source_text: str) -> dict:
    """``{ok, reason, evidence[]}``; ``evidence`` lists the verified line ranges."""
    reqs = outcome.get("requirements") or []
    if not reqs:
        return {"ok": False, "reason": "No requirements were listed.", "evidence": []}
    if outcome.get("identity") and len(reqs) == 1 and _multi_part(step_text):
        return {"ok": False, "reason": "A single unchanged block cannot satisfy a multi-part step.", "evidence": []}
    lines = (source_text or "").splitlines()
    normalized_all = _norm(source_text)
    evidence = []
    for i, req in enumerate(reqs, 1):
        ev = req.get("evidence") or {}
        quote = _norm(ev.get("quote") or "")
        if len(quote) < MIN_QUOTE_CHARS:
            return {"ok": False, "reason": f"Requirement {i} has no quoted lines.", "evidence": evidence}
        s, e = ev.get("start_line"), ev.get("end_line")
        if s is None or e is None:
            if not outcome.get("identity"):
                return {"ok": False, "reason": f"Requirement {i} has no line range.", "evidence": evidence}
            if quote not in normalized_all:
                return {"ok": False, "reason": "The quoted code is not in the file.", "evidence": evidence}
            evidence.append({"text": req.get("text", ""), "quote": ev.get("quote", "")[:400]})
            continue
        if s < 1 or e < s or e > len(lines):
            return {"ok": False, "reason": f"Requirement {i} cites lines outside the file.", "evidence": evidence}
        window = _norm("\n".join(lines[s - 1:e]))
        if quote not in window:
            return {"ok": False, "reason": f"Requirement {i}: the quote is not in lines {s}-{e}.", "evidence": evidence}
        evidence.append({"text": req.get("text", ""), "start_line": s, "end_line": e, "quote": ev.get("quote", "")[:400]})
    return {"ok": True, "reason": "", "evidence": evidence}


def _multi_part(step_text: str) -> bool:
    """True when the step reads as several requirements (list items or 'and' clauses)."""
    text = step_text or ""
    bullets = len(re.findall(r"(?m)^\s*(?:[-*\u2022]|\d+[.)])\s+\S", text))
    return bullets >= 2 or text.count(";") >= 1 or len(re.findall(r"\b(?:and|also|then|both)\b", text, re.I)) >= 2


def excerpts_for_review(evidence: list, source_text: str) -> list:
    """Re-read the verified line ranges from the file; never the model's prose."""
    lines = (source_text or "").splitlines()
    out = []
    for item in evidence:
        s, e = item.get("start_line"), item.get("end_line")
        if s and e:
            out.append({"requirement": item.get("text", ""), "lines": f"{s}-{e}", "code": "\n".join(lines[s - 1:e])})
        else:
            out.append({"requirement": item.get("text", ""), "lines": "", "code": item.get("quote", "")})
    return out
