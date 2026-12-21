"""PR4: an 'already present' claim closes a step only when proven; prose never does."""
import asyncio

from services import build_final_review, build_sequence
from services.plan_artifact import (
    apply_segment_coverage,
    compute_plan_coverage,
    is_retryable_reason,
    is_unverified_noop_reason,
    plain_skip_reason,
    retry_detail,
    _skip_is_already_done,
)
from services.plan_step_outcome import UNVERIFIED_NOOP_REASON
from services.task_planner import create_tasks, list_tasks
from services import verified_existing
from tests.test_plan_build_qa_branch import plan_db  # noqa: F401

STEPS = [{"filename": "a.ts", "symbol": "Wrapper", "description": "add Wrapper"},
         {"filename": "b.ts", "symbol": "Other", "description": "add Other"}]
ROW = {"filename": "a.ts", "symbol": "Wrapper", "evidence": [{"text": "t"}], "excerpts": [{"requirement": "t", "code": "x"}]}


def test_unverified_noop_is_retryable_and_never_done():
    reason = UNVERIFIED_NOOP_REASON + ": no usable evidence."
    assert is_unverified_noop_reason(reason) and is_retryable_reason(reason)
    assert not _skip_is_already_done(reason)  # it says "no change" but is not completion
    assert "nothing confirmed the step was already done" in plain_skip_reason(
        {"filename": "a.ts", "symbol": "Wrapper", "reason": reason})
    assert "Quote the existing lines" in retry_detail(reason)
    assert retry_detail("QA found the step incomplete: missing x").startswith("Previous attempt was incomplete: ")


def test_coverage_counts_verified_rows_but_not_prose_or_unverified_noops():
    cov = compute_plan_coverage(STEPS, {"verified_existing": [ROW],
                                        "skipped_changes": [{"filename": "b.ts", "symbol": "Other",
                                                             "reason": UNVERIFIED_NOOP_REASON}]})
    assert [c["symbol"] for c in cov["covered"]] == ["Wrapper"]
    assert not cov["ok"] and cov["pending"] and cov["pending"][0]["symbol"] == "Other"
    prose = compute_plan_coverage(STEPS[:1], {"skipped_changes": [{"filename": "a.ts", "symbol": "Wrapper",
                                                                   "reason": "QA found the step incomplete: nope"}]})
    assert not prose["ok"]


def test_segment_coverage_records_verified_verdict(plan_db):
    sid = plan_db["sid"]
    create_tasks(sid, "run", [{"title": "a", "detail": "d", "kind": "code", "filename": "a.ts", "symbol": "Wrapper", "source": "plan"}])
    cov = compute_plan_coverage(STEPS[:1], {"verified_existing": [ROW]})
    key = build_sequence.key({"filename": "a.ts", "symbol": "Wrapper"})
    out = apply_segment_coverage(sid, "run", cov, {key}, verified_existing_keys={key})
    assert out[0]["status"] == "done" and out[0]["verdict"] == "verified_existing"
    assert out[0]["result_summary"] == "Already present (verified)"
    assert list_tasks(sid, "run")[0]["verdict"] == "verified_existing"


def _run(coro):
    return asyncio.run(coro)


def test_confirm_accepts_only_an_explicit_satisfied_review():
    async def yes(*a, **k):
        return {"satisfied": True, "unmet": []}

    async def no(*a, **k):
        return {"satisfied": False, "unmet": ["missing export"]}

    async def boom(*a, **k):
        raise TimeoutError()

    ok, bad = _run(verified_existing.confirm([ROW], STEPS, session_id="s", user_id="u", qa_enabled=True, review=yes))
    assert len(ok) == 1 and not bad
    ok, bad = _run(verified_existing.confirm([ROW], STEPS, session_id="s", user_id="u", qa_enabled=True, review=no))
    assert not ok and "missing export" in bad[0]["reason"] and is_unverified_noop_reason(bad[0]["reason"])
    ok, bad = _run(verified_existing.confirm([ROW], STEPS, session_id="s", user_id="u", qa_enabled=True, review=boom))
    assert not ok and is_unverified_noop_reason(bad[0]["reason"])
    ok, bad = _run(verified_existing.confirm([ROW], STEPS, session_id="s", user_id="u", qa_enabled=False, review=yes))
    assert not ok and bad  # QA off: the claim stays unverified


def test_journal_helpers_find_verified_files_and_keys():
    history = [{"state": "request"}, {"state": "verified_existing", "verified": [{"filename": "a.ts", "symbol": "Wrapper"}]}]
    assert build_final_review.verified_files(history) == {"a.ts"}
    assert build_sequence.verified_keys(history) == {build_sequence.key({"filename": "a.ts", "symbol": "Wrapper"})}


def test_final_review_accepts_findings_on_verified_files_and_repair_reopens_the_step():
    raw = '{"complete": true, "reviewed_paths": [], "issues": [{"filename": "a.ts", "symbol": "Wrapper", "reason": "wrong"}]}'
    issues = build_final_review._issues(raw, {}, extra={"a.ts"})
    assert issues[0]["filename"] == "a.ts"
    repairs = build_sequence.repair_steps(issues, STEPS, {}, verified={"a.ts"})
    assert [r["symbol"] for r in repairs] == ["Wrapper"]
