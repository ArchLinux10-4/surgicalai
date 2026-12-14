"""Edit-mode QA heal: review -> report -> fix -> re-review.

Scenario reconstructed from a real failed run on the packaged Mac app
(sandbox run8 / ``p11_F``). The build agent added ``request_id_middleware`` but
forgot ``await`` on ``call_next``. The reviewer caught it and reported where.
The build agent then returned a CORRECT fix: it kept ``auth_middleware`` as it
was and put the corrected middleware in ``file_level_insert`` (a new function
belongs outside the symbol). The pipeline lost that fix and re-review blocked
the same bug again, so the user got a blocked card for a bug that had already
been fixed.

These tests drive the real pipeline. Only the two model calls are scripted.
"""
from __future__ import annotations

import pytest

from qa_heal_harness import (
    MISSING_AWAIT, ScriptedReviewer, qa_result, run_heal_scenario, surgical_edit,
)

ANCHOR = "# ─── Routers ──────────────────────────────────────────────────────────────────"

AUTH_MW = '''@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if request.method == "OPTIONS":
        return await call_next(request)
    if not path.startswith("/api/"):
        return await call_next(request)
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not token:
        return JSONResponse(status_code=401, content={"detail": "Not authenticated"})
    request.state.user_id = token
    return await call_next(request)
'''

MAIN_PY = f'''"""App entry point."""
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI()


{AUTH_MW}

{ANCHOR}
from routers import chat
'''

BUGGY_MW = '''

@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = resolve_request_id(request.headers.get(REQUEST_ID_HEADER))
    request.state.request_id = request_id
    response = call_next(request)
    response.headers[REQUEST_ID_HEADER] = request_id
    return response
'''

FIXED_MW = BUGGY_MW.replace("response = call_next(request)", "response = await call_next(request)")

FILES = [{
    "id": "f-main", "filename": "backend/main.py", "content": MAIN_PY,
    "language": "python", "file_type": "code",
}]

REQUEST = (
    "Add a request_id_middleware right after auth_middleware that stamps an "
    "X-Request-ID header on every response, including 401/429."
)

BUG_REPORT = (
    "Missing `await` on call_next(request). `response = call_next(request)` yields a "
    "coroutine, so `response.headers` raises AttributeError on every request. "
    "The fix is `response = await call_next(request)`."
)


def the_reviewer() -> ScriptedReviewer:
    """Reads what it is shown. Only approves middleware it can actually see."""

    def rule(shown: str) -> dict:
        if MISSING_AWAIT.search(shown):
            return qa_result(
                "blocked", 2,
                "request_id_middleware calls call_next(request) without await.",
                logic_errors=[BUG_REPORT],
            )
        if "request_id_middleware" not in shown:
            return qa_result(
                "blocked", 3,
                "The requested request_id_middleware is not in the change.",
                plan_deviation="request_id_middleware was not added.",
            )
        if "await call_next(request)" in shown.split("request_id_middleware", 1)[1]:
            return qa_result("safe", 9, "request_id_middleware awaits call_next; ordering is right.")
        return qa_result("blocked", 3, "Cannot verify request_id_middleware awaits call_next.")

    return ScriptedReviewer(rule)


# What the build agent first writes: auth_middleware plus the buggy middleware.
FIRST_EDIT = surgical_edit(
    filename="backend/main.py",
    symbol="auth_middleware",
    description="Add request_id_middleware after auth_middleware",
    new_code=AUTH_MW.rstrip("\n") + "\n" + BUGGY_MW.rstrip("\n"),
)


def fix_returns_symbol_unchanged_plus_file_level_insert():
    """The shape the real builder returned in the failed run."""
    return surgical_edit(
        filename="backend/main.py",
        symbol="auth_middleware",
        description="Await call_next in request_id_middleware",
        new_code=AUTH_MW.rstrip("\n"),
        file_level_anchor=ANCHOR,
        file_level_insert=(
            "from middleware.request_id import REQUEST_ID_HEADER, resolve_request_id\n"
            + FIXED_MW.rstrip("\n") + "\n"
        ),
    )


def fix_returns_whole_symbol_corrected():
    return surgical_edit(
        filename="backend/main.py",
        symbol="auth_middleware",
        description="Await call_next in request_id_middleware",
        new_code=AUTH_MW.rstrip("\n") + "\n" + FIXED_MW.rstrip("\n"),
    )


# ── The report reaches the builder ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_builder_is_sent_what_review_found_and_where(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, fix_returns_whole_symbol_corrected()],
    )
    assert len(t.builder_calls) == 2, "one edit call and one fix call"
    sent = t.fix_request_text(1)
    assert "BLOCKED" in sent and "2/10" in sent
    assert "Missing `await` on call_next(request)" in sent, "the reviewer's finding"
    assert "auth_middleware" in sent, "which symbol"
    assert "response = call_next(request)" in sent, "the code the builder must fix"


# ── The fix lands and the reviewer re-reads it ─────────────────────────────

@pytest.mark.asyncio
async def test_whole_symbol_fix_heals(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, fix_returns_whole_symbol_corrected()],
    )
    assert [r.verdict["verdict"] for r in t.reviews] == ["blocked", "safe"]
    code = t.shipped_code()
    assert "response = await call_next(request)" in code
    assert not MISSING_AWAIT.search(code)


@pytest.mark.asyncio
async def test_fix_moved_to_file_level_insert_replaces_the_buggy_symbol_code(monkeypatch):
    """The real failure: builder returns the symbol unchanged + a file-level insert."""
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, fix_returns_symbol_unchanged_plus_file_level_insert()],
    )
    code = t.shipped_code()
    assert not MISSING_AWAIT.search(code), (
        "the buggy middleware is still in the change the user would apply:\n" + code
    )
    assert "response = await call_next(request)" in code
    assert "accepted_via_file_level_only" not in "".join(t.log_names()), t.log_names()


@pytest.mark.asyncio
async def test_reviewer_sees_the_fix_on_re_review(monkeypatch):
    """Re-review must be shown the corrected code, wherever the builder put it."""
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, fix_returns_symbol_unchanged_plus_file_level_insert()],
    )
    assert len(t.reviews) == 2
    second = t.reviews[1]
    assert "response = await call_next(request)" in second.shown, (
        "re-review never saw the corrected middleware:\n" + second.shown
    )
    assert second.qa_feedback and second.qa_feedback["verdict"] == "blocked", (
        "re-review must be told what it reported the first time"
    )


@pytest.mark.asyncio
async def test_card_is_safe_after_a_good_fix(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, fix_returns_symbol_unchanged_plus_file_level_insert()],
    )
    qa = t.final_change().get("qa_result") or {}
    assert qa.get("verdict") == "safe", qa
    assert qa.get("qa_score", 0) >= 8


# ── A bad fix is reported honestly ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_unfixed_bug_stays_blocked_with_the_real_reason(monkeypatch):
    still_buggy = surgical_edit(
        filename="backend/main.py", symbol="auth_middleware",
        description="try again",
        new_code=AUTH_MW.rstrip("\n") + "\n" + BUGGY_MW.rstrip("\n"),
    )
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, still_buggy],
    )
    qa = t.final_change().get("qa_result") or {}
    assert qa.get("verdict") == "blocked"
    assert "await" in (qa.get("summary") or "") + " ".join(qa.get("logic_errors") or [])


# ── Cost: one review per round, never a duplicate ──────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("fix", [
    fix_returns_whole_symbol_corrected,
    fix_returns_symbol_unchanged_plus_file_level_insert,
], ids=["whole_symbol", "file_level_insert"])
async def test_exactly_two_reviews_for_one_fix_round(monkeypatch, fix):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, fix()],
    )
    assert len(t.reviews) == 2, [r.verdict["verdict"] for r in t.reviews]
    assert len(t.builder_calls) == 2


# ── The log says exactly what happened ─────────────────────────────────────

@pytest.mark.asyncio
async def test_heal_outcome_log_records_report_attempt_and_result(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, fix_returns_symbol_unchanged_plus_file_level_insert()],
    )
    (rec,) = t.log("qa_heal_outcome")
    assert rec["outcome"] == "healed"
    assert rec["symbol"] == "auth_middleware" and rec["filename"] == "backend/main.py"
    assert rec["rounds_allowed"] == 1 and rec["rounds_used"] == 1
    assert rec["first_review"]["verdict"] == "blocked" and rec["first_review"]["score"] == 2
    assert any("await" in f for f in rec["first_review"]["findings"]), rec["first_review"]
    (att,) = rec["attempts"]
    assert att["accepted"] is True and att["re_review_score"] == 9
    assert rec["final_verdict"] == "safe" and rec["final_score"] == 9


@pytest.mark.asyncio
async def test_heal_outcome_log_says_unhealed_when_fix_fails(monkeypatch):
    still_buggy = surgical_edit(
        filename="backend/main.py", symbol="auth_middleware", description="again",
        new_code=AUTH_MW.rstrip("\n") + "\n" + BUGGY_MW.rstrip("\n"),
    )
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, still_buggy],
    )
    (rec,) = t.log("qa_heal_outcome")
    assert rec["outcome"] == "unhealed"
    assert rec["final_verdict"] == "blocked" and rec["final_score"] == 2


@pytest.mark.asyncio
async def test_no_heal_log_when_review_is_clean(monkeypatch):
    clean = ScriptedReviewer(lambda shown: qa_result("safe", 9, "fine"))
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=clean,
        rounds=[surgical_edit(
            filename="backend/main.py", symbol="auth_middleware", description="ok",
            new_code=AUTH_MW.rstrip("\n") + "\n" + FIXED_MW.rstrip("\n"),
        )],
    )
    assert t.log("qa_heal_outcome") == []
    assert len(t.builder_calls) == 1, "no fix call when nothing is blocked"


# ── More than one round ────────────────────────────────────────────────────

def _still_buggy(n: int = 1):
    """A different attempt that still has the bug (identical code is skipped)."""
    return surgical_edit(
        filename="backend/main.py", symbol="auth_middleware", description=f"try {n}",
        new_code=AUTH_MW.rstrip("\n") + "\n"
        + BUGGY_MW.rstrip("\n").replace(
            "request.state.request_id = request_id",
            f"request.state.request_id = request_id  # attempt {n}",
        ),
    )


@pytest.mark.asyncio
async def test_second_round_gets_a_second_chance_and_remembers_the_first(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, _still_buggy(1), fix_returns_whole_symbol_corrected()],
        settings={"qa_auto_fix_rounds": "2"},
    )
    assert [r.verdict["verdict"] for r in t.reviews] == ["blocked", "blocked", "safe"]
    assert len(t.builder_calls) == 3
    assert "already tried and rejected" in t.fix_request_text(2), (
        "round 2 must be told round 1 failed"
    )
    (rec,) = t.log("qa_heal_outcome")
    assert rec["outcome"] == "healed" and rec["rounds_used"] == 2
    assert not MISSING_AWAIT.search(t.shipped_code())


@pytest.mark.asyncio
async def test_rounds_exhausted_is_blocked_not_silently_passed(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, _still_buggy(1), _still_buggy(2)],
        settings={"qa_auto_fix_rounds": "2"},
    )
    assert len(t.builder_calls) == 3, "no more fix calls than the setting allows"
    qa = t.final_change()["qa_result"]
    assert qa["verdict"] == "blocked"


@pytest.mark.asyncio
async def test_zero_rounds_never_calls_the_builder_again(monkeypatch):
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT], settings={"qa_auto_fix_rounds": "0"},
    )
    assert len(t.builder_calls) == 1
    assert t.final_change()["qa_result"]["verdict"] == "blocked"
    (rec,) = t.log("qa_heal_outcome")
    assert rec["outcome"] == "not_attempted"
