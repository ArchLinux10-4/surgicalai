"""Typed non-edit replies for one plan step (strict JSON, pure).

A step worker normally answers with an edit. Two other replies are legitimate:

* ``already_satisfied``: every requirement already exists unchanged. The worker
  lists each requirement with the exact lines that satisfy it. The app checks the
  lines mechanically (``step_evidence.verify_existing``); the prose proves nothing.
* ``questions``: the step cannot be decided from the code and the plan.

Neither shape overlaps ``parse_plan_step_refusal`` (which allows only
filename/symbol/description/new_code/old_code/reason/explanation/notes).
"""
from __future__ import annotations

import json
from typing import Optional

MAX_REQUIREMENTS = 12

# An edit that changed nothing while nothing proved the step was already done.
# Distinct from a QA verdict so the retry text and the label tell the truth.
# (Constants live here, a leaf module, so plan_artifact and the pipeline can both import them.)
UNVERIFIED_NOOP_MARK = "nothing confirmed the step was already done"
UNVERIFIED_NOOP_REASON = "The step made no change and nothing confirmed the step was already done"
VERIFIED_EXISTING_REASON = "Already present (verified)"


def _body(raw) -> Optional[dict]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        obj = json.loads(raw.strip())
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _int(v) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def parse_step_outcome(raw) -> Optional[dict]:
    """``{"kind": "already_satisfied" | "questions", ...}`` or ``None`` for anything else."""
    obj = _body(raw)
    if obj is None:
        return None
    if obj.get("already_satisfied") is True:
        reqs = []
        for item in obj.get("requirements") or []:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            ev = item.get("evidence") if isinstance(item.get("evidence"), dict) else {}
            reqs.append({
                "text": text,
                "evidence": {
                    "start_line": _int(ev.get("start_line")),
                    "end_line": _int(ev.get("end_line")),
                    "quote": str(ev.get("quote") or ""),
                },
            })
        return {
            "kind": "already_satisfied",
            "filename": str(obj.get("filename") or ""),
            "symbol": str(obj.get("symbol") or ""),
            "description": str(obj.get("description") or "")[:500],
            "requirements": reqs[:MAX_REQUIREMENTS],
        }
    if isinstance(obj.get("questions"), list) and obj["questions"] and not (
        obj.get("new_code") or obj.get("old_code") or obj.get("operations")
    ):
        from services.plan_questions import normalize_questions_payload
        questions = normalize_questions_payload(obj)
        if questions:
            return {
                "kind": "questions",
                "filename": str(obj.get("filename") or ""),
                "symbol": str(obj.get("symbol") or ""),
                "questions": questions,
            }
    return None


def bare_reply(text) -> Optional[str]:
    """The JSON of a reply that answers without an edit block, else ``None``.

    The editor may ask to read more, say the step is already done, ask the user
    a question, or say why it cannot write one edit.
    """
    from services.model_context import parse_need_context
    from services.pipeline import _extract_json_from_text, parse_plan_step_refusal
    if not isinstance(text, str) or "<surgical_edit>" in text:
        return None
    bare = _extract_json_from_text(text)
    if not isinstance(bare, str):
        return None
    if parse_need_context(bare) or parse_step_outcome(bare) or parse_plan_step_refusal(bare):
        return bare
    return None


STEP_OUTCOME_RULES = (
    "- If every requirement of this step already exists unchanged, do NOT rewrite code to prove it. "
    "Reply with one JSON block: {\"filename\": ..., \"symbol\": ..., \"already_satisfied\": true, "
    "\"requirements\": [{\"text\": <requirement>, \"evidence\": {\"start_line\": N, \"end_line\": N, "
    "\"quote\": <exact existing lines>}}]} listing EACH requirement with the lines that satisfy it.\n"
    "- If the step cannot be decided from the code and the plan, reply with "
    "{\"filename\": ..., \"symbol\": ..., \"questions\": [{\"question\": ..., \"options\": "
    "[{\"label\": ..., \"description\": ...}, ...]}]} (at most 3 questions, 2 or 3 options each) instead of an edit.\n"
)
