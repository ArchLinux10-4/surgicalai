"""Deterministic harness for the Edit-mode review -> fix -> re-review loop.

The loop under test is the one a person would run by hand:

    1. the build agent writes an edit,
    2. a reviewer reads it and reports what is wrong and where,
    3. the build agent receives that report and writes a corrected edit,
    4. the reviewer reads the corrected edit and says whether it is right now.

Everything here runs the REAL ``run_natural_pipeline_stream`` code. Only the
two model calls are scripted:

* the build agent  -> ``rounds`` (fake Claude stream, consumed in call order)
* the reviewer     -> ``ScriptedReviewer`` (a rule-based reviewer that reads the
  code it is actually shown, so it only approves code that is genuinely right
  and visible to it)

Every call is recorded in ``HealTrace`` so a test can assert exactly what the
reviewer said, what the builder was sent, and what the reviewer saw the second
time.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from loop_harness import _run, _text_events, _user_text


def surgical_edit(**fields) -> list:
    """A build-agent turn containing one <surgical_edit> block."""
    return _text_events("<surgical_edit>" + json.dumps(fields) + "</surgical_edit>")


def qa_result(verdict: str, score: int, summary: str, **extra) -> dict:
    out = {
        "verdict": verdict,
        "qa_score": score,
        "summary": summary,
        "import_issues": [],
        "downstream_risks": [],
        "type_errors": [],
        "logic_errors": [],
        "plan_deviation": "",
        "risk_verdicts": [],
    }
    out.update(extra)
    return out


@dataclass
class ReviewCall:
    symbol: str
    new_code: str
    description: str
    same_run: str
    qa_feedback: dict | None
    verdict: dict
    user_request: str | None = None

    @property
    def shown(self) -> str:
        """Everything the reviewer was given to read for this change."""
        return "\n".join([self.new_code, self.description, self.same_run])


@dataclass
class ScriptedReviewer:
    """Rule-based reviewer. ``rule(shown_text) -> qa_result dict``."""

    rule: callable
    calls: list = field(default_factory=list)

    async def __call__(self, **kw):
        shown = "\n".join([
            kw.get("new_code") or "",
            kw.get("change_description") or "",
            kw.get("same_run_context") or "",
        ])
        verdict = self.rule(shown)
        self.calls.append(ReviewCall(
            symbol=kw.get("symbol_path") or "",
            new_code=kw.get("new_code") or "",
            description=kw.get("change_description") or "",
            same_run=kw.get("same_run_context") or "",
            qa_feedback=kw.get("qa_feedback"),
            verdict=verdict,
            user_request=kw.get("user_request"),
        ))
        return verdict


@dataclass
class HealTrace:
    events: list
    logs: list
    reviewer: ScriptedReviewer
    client: object

    # -- reviewer ---------------------------------------------------------
    @property
    def reviews(self) -> list:
        return self.reviewer.calls

    # -- builder ----------------------------------------------------------
    @property
    def builder_calls(self) -> list:
        """Every build-agent call: [0] is the edit, [1:] are fix requests."""
        return self.client.messages.calls

    def fix_request_text(self, n: int = 1) -> str:
        return _user_text(self.builder_calls[n])

    # -- pipeline decisions ----------------------------------------------
    def log_names(self) -> list:
        return [name for name, _ in self.logs]

    def log(self, name: str) -> list:
        return [kw for n, kw in self.logs if n == name]

    # -- the card the user sees --------------------------------------------
    def cards(self) -> list:
        return [e for e in self.events if e.get("type") == "smart_result"]

    def early_card(self) -> dict:
        """The first card the user gets (what Apply would act on right away)."""
        cards = self.cards()
        assert cards, [e.get("type") for e in self.events]
        return json.loads(cards[0]["content"])

    def final_card(self) -> dict:
        """The card as the app shows it once QA is done.

        Same merge the server runs when it saves the message: early card plus
        the ``qa_note`` events (review result and, if healed, the healed fields).
        """
        from services.qa_notes import merge_qa_notes

        cards = self.cards()
        assert cards, [e.get("type") for e in self.events]
        result = json.loads(cards[-1]["content"])
        notes = [e for e in self.events if e.get("type") == "qa_note"]
        return merge_qa_notes(result, notes)

    def final_change(self) -> dict:
        card = self.final_card()
        for fd in (card.get("changes_by_file") or {}).values():
            if fd.get("changes"):
                return fd["changes"][0]
        raise AssertionError(card)

    def shipped_code(self) -> str:
        """All code the user would be applying for the change.

        The symbol's ``new_code`` plus every file-level companion operation.
        """
        ch = self.final_change()
        parts = [ch.get("new_code") or ""]
        for op in ch.get("operations") or []:
            parts.append(str(op.get("replace") or op.get("new_code") or ""))
        return "\n".join(parts)


async def run_heal_scenario(monkeypatch, *, request, files, rounds, reviewer,
                            settings=None, family="claude", client=None,
                            has_anthropic_key=True, preflight=False) -> HealTrace:
    """``preflight=False`` turns the preflight gate off, so the reviewer loop is what is tested.

    The scripted first edits here are deliberately wrong, often by naming something that is not
    defined, which is exactly what preflight holds before QA ever sees it. Pass ``preflight=True``
    to leave the setting alone and get the product default.
    """
    from services import pipeline

    monkeypatch.setattr(pipeline, "run_qa_agent", reviewer)
    logs: list = []
    st = {
        "qa_enabled": "1",
        "qa_diff_first": "1",
        "qa_auto_fix_rounds": "1",
    }
    if not preflight:
        st["preflight_gate"] = "off"
    st.update(settings or {})
    client, events = await _run(
        monkeypatch, request, rounds=rounds, session_files=files,
        logs=logs, settings=st, family=family, client=client,
        has_anthropic_key=has_anthropic_key,
    )
    return HealTrace(events=events, logs=logs, reviewer=reviewer, client=client)


MISSING_AWAIT = re.compile(r"=\s*call_next\(request\)")
