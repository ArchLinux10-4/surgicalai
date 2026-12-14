"""A fix request that asks to look at the repo must not burn the heal round.

Found in a live run (sandbox heal A/B, control S1N): during the correction the
build agent wrote ``<repo_request>{"tool":"find_files",...}</repo_request>``, the
tag it uses for repo tools in the main turn. The correction loop only understands
``<search_request>`` and ``<file_request>``, so it logged
``qa_retry_correction_no_edit_no_react`` and gave up: the round was wasted and the
card stayed blocked even though the builder was one answer away from a fix.
"""
from __future__ import annotations

import pytest

from loop_harness import _text_events
from qa_heal_harness import MISSING_AWAIT, run_heal_scenario
from test_qa_heal_loop import (
    FILES, FIRST_EDIT, REQUEST, fix_returns_whole_symbol_corrected, the_reviewer,
)

REPO_REQUEST_TURN = _text_events(
    "Before fixing, let me check the disk.\n\n"
    '<repo_request>{"tool":"find_files","pattern":"request_id"}</repo_request>'
)


@pytest.mark.asyncio
async def test_repo_request_in_a_fix_gets_an_answer_and_the_builder_continues(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, REPO_REQUEST_TURN, fix_returns_whole_symbol_corrected()],
    )
    assert len(t.builder_calls) == 3, (
        "edit, the fix turn that asked to look, and the follow-up that fixes it; "
        f"got {len(t.builder_calls)} calls: {t.log_names()}"
    )
    assert [r.verdict["verdict"] for r in t.reviews] == ["blocked", "safe"]
    code = t.shipped_code()
    assert "response = await call_next(request)" in code
    assert not MISSING_AWAIT.search(code)
    assert "qa_retry_correction_no_edit_no_react" not in t.log_names()


@pytest.mark.asyncio
async def test_the_builder_is_told_what_it_can_use_instead(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, REPO_REQUEST_TURN, fix_returns_whole_symbol_corrected()],
    )
    from loop_harness import _user_text
    follow_up = _user_text(t.builder_calls[2])
    assert "<file_request>" in follow_up
    assert "not available" in follow_up.lower()
    assert "<surgical_edit>" in follow_up


@pytest.mark.asyncio
async def test_a_builder_that_keeps_asking_is_bounded(monkeypatch):
    """Asking again and again must not loop forever; the card stays honestly blocked."""
    again = REPO_REQUEST_TURN
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, again, again, again, again, again, again],
    )
    assert len(t.builder_calls) <= 6, len(t.builder_calls)
    assert [r.verdict["verdict"] for r in t.reviews][-1] == "blocked"
    assert MISSING_AWAIT.search(t.shipped_code()), "unfixed code must not be presented as fixed"
