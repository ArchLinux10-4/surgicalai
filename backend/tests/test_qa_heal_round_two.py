"""Edit-mode QA heal, round 2: a second fix must REPLACE the first, not sit next to it.

Seen live (sandbox S6, two rounds allowed): the builder moves the new
``request_id_middleware`` out of the symbol into ``file_level_insert``. Round 1's
insert still has the bug. Round 2 sends a corrected insert. The pipeline queued
the round-2 insert as a second companion op and left the round-1 op in place, so
the card shipped BOTH copies (one with the bug), the reviewer was shown both,
and it blocked on the old copy again. Round 2 could never recover from a failed
round 1. The log even said ``corrected_code_identical_to_original`` for a
correction that was accepted.

These tests drive the real pipeline; only the two model calls are scripted.
"""
from __future__ import annotations

import pytest

from qa_heal_harness import (
    MISSING_AWAIT, run_heal_scenario, surgical_edit,
)
from test_qa_heal_loop import (
    ANCHOR, AUTH_MW, BUGGY_MW, FILES, FIRST_EDIT, FIXED_MW, REQUEST, the_reviewer,
)

IMPORT_LINE = "from middleware.request_id import REQUEST_ID_HEADER, resolve_request_id\n"


def _insert_fix(mw: str, description: str, anchor: str = ANCHOR, with_import: bool = True):
    """The builder keeps the symbol as it was and puts the middleware in an insert."""
    return surgical_edit(
        filename="backend/main.py",
        symbol="auth_middleware",
        description=description,
        new_code=AUTH_MW.rstrip("\n"),
        file_level_anchor=anchor,
        file_level_insert=(IMPORT_LINE if with_import else "") + mw.rstrip("\n") + "\n",
    )


def _still_buggy_insert():
    # Different text from the first edit (identical code is skipped), same bug.
    return _insert_fix(
        BUGGY_MW.replace("request.state.request_id = request_id",
                         "request.state.request_id = request_id  # try 1"),
        "Move request_id_middleware out of auth_middleware",
    )


def _fixed_insert(anchor: str = ANCHOR):
    return _insert_fix(FIXED_MW, "Await call_next in request_id_middleware", anchor=anchor)


@pytest.mark.asyncio
async def test_round_two_insert_replaces_the_failed_round_one_insert(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, _still_buggy_insert(), _fixed_insert()],
        settings={"qa_auto_fix_rounds": "2"},
    )
    assert [r.verdict["verdict"] for r in t.reviews] == ["blocked", "blocked", "safe"]
    (rec,) = t.log("qa_heal_outcome")
    assert rec["outcome"] == "healed" and rec["rounds_used"] == 2
    shipped = t.shipped_code()
    assert not MISSING_AWAIT.search(shipped), "the buggy round-1 copy still ships"


@pytest.mark.asyncio
async def test_only_one_copy_of_the_middleware_ships(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, _still_buggy_insert(), _fixed_insert()],
        settings={"qa_auto_fix_rounds": "2"},
    )
    assert t.shipped_code().count("async def request_id_middleware") == 1


@pytest.mark.asyncio
async def test_reviewer_is_not_shown_the_replaced_round_one_code(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, _still_buggy_insert(), _fixed_insert()],
        settings={"qa_auto_fix_rounds": "2"},
    )
    last = t.reviews[-1]
    assert not MISSING_AWAIT.search(last.shown)
    assert last.same_run.count("async def request_id_middleware") == 1


@pytest.mark.asyncio
async def test_replacement_works_when_round_two_uses_a_different_anchor(monkeypatch):
    """What matters is the code it defines, not that the anchor line matches."""
    other_anchor = "from fastapi.responses import JSONResponse"
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, _still_buggy_insert(), _fixed_insert(anchor=other_anchor)],
        settings={"qa_auto_fix_rounds": "2"},
    )
    (rec,) = t.log("qa_heal_outcome")
    assert rec["outcome"] == "healed"
    assert not MISSING_AWAIT.search(t.shipped_code())
    assert t.shipped_code().count("async def request_id_middleware") == 1


@pytest.mark.asyncio
async def test_an_accepted_insert_is_not_logged_as_identical_to_original(monkeypatch):
    # From round 2 the symbol is already back to its original text, so the
    # insert is the whole change. That used to be logged as a rejection.
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, _still_buggy_insert(), _fixed_insert()],
        settings={"qa_auto_fix_rounds": "2"},
    )
    bad = [kw for kw in t.log("qa_retry_correction_not_accepted")
           if kw.get("reason") == "corrected_code_identical_to_original"]
    assert bad == [], "an accepted file-level insert was logged as rejected"
    accepted = t.log("qa_retry_correction_accepted_via_file_level_only")
    assert [kw["retry_round"] for kw in accepted] == [1]


@pytest.mark.asyncio
async def test_round_two_replacement_of_the_same_line_replaces_round_one(monkeypatch):
    """Same rule for a file-level REPLACEMENT: re-targeting the same text rewrites it."""
    from qa_heal_harness import ScriptedReviewer, qa_result

    line = "from fastapi.responses import JSONResponse"

    def rule(shown: str) -> dict:
        if "# v2" in shown:
            return qa_result("safe", 9, "The import now matches what the code uses.")
        return qa_result("blocked", 2, "The import line is wrong: it must end with '# v2'.")

    def replace_import(version: str):
        return surgical_edit(
            filename="backend/main.py", symbol="auth_middleware",
            description=f"Fix the import ({version})",
            old_code=line, new_code=f"{line}, Response  # {version}",
        )

    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=ScriptedReviewer(rule),
        rounds=[FIRST_EDIT, replace_import("v1"), replace_import("v2")],
        settings={"qa_auto_fix_rounds": "2"},
    )
    shipped = t.shipped_code()
    assert "# v2" in shipped
    assert "# v1" not in shipped, "the failed round-1 replacement still ships"
    last = t.reviews[-1]
    assert "# v1" not in last.same_run
    (rec,) = t.log("qa_heal_outcome")
    assert rec["outcome"] == "healed" and rec["rounds_used"] == 2


@pytest.mark.asyncio
async def test_unrelated_inserts_from_two_rounds_are_both_kept(monkeypatch):
    """Round 1 adds the import; round 2 adds the (different) function. Both stay."""
    import_only = surgical_edit(
        filename="backend/main.py", symbol="auth_middleware",
        description="Add the import",
        new_code=AUTH_MW.rstrip("\n") + "\n" + BUGGY_MW.rstrip("\n"),
        file_level_anchor="from fastapi.responses import JSONResponse",
        file_level_insert=IMPORT_LINE,
    )
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, import_only, _fixed_insert(anchor=ANCHOR)],
        settings={"qa_auto_fix_rounds": "2"},
    )
    shipped = t.shipped_code()
    assert shipped.count("from middleware.request_id import") >= 1
    assert shipped.count("async def request_id_middleware") == 1
    assert not MISSING_AWAIT.search(shipped)
