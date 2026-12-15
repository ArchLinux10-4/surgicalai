"""Blocked plan-build QA demotes coverage and becomes a retryable follow-on."""

from __future__ import annotations


def test_blocked_qa_becomes_pending_not_covered():
    from services.plan_artifact import compute_plan_coverage, is_retryable_reason, plain_skip_reason
    from services.plan_build_qa import apply_blocked_qa_skips, step_review_section

    parsed = {
        "changes_by_file": {
            "InlineDiffCard.tsx": {
                "filename": "InlineDiffCard.tsx",
                "changes": [{
                    "id": "c1",
                    "symbol": {"name": "ConfidenceBadge"},
                    "new_code": "x",
                    "original_code": "y",
                    "qa_result": {
                        "verdict": "blocked",
                        "qa_score": 3,
                        "summary": "compact unused",
                        "logic_errors": [
                            "`compact` is destructured but never used. Editor 9/10 missing."
                        ],
                        "plan_deviation": "The plan asked for Editor label.",
                    },
                }],
            },
        },
        "skipped_changes": [],
    }
    added = apply_blocked_qa_skips(parsed)
    assert len(added) == 1
    assert "QA found the step incomplete" in added[0]["reason"]

    cov = compute_plan_coverage(
        [{"filename": "InlineDiffCard.tsx", "symbol": "ConfidenceBadge"}],
        parsed,
    )
    assert {"filename": "InlineDiffCard.tsx", "symbol": "ConfidenceBadge"} not in cov["covered"]
    assert cov["pending"]
    assert is_retryable_reason(cov["pending"][0]["reason"])

    plain = plain_skip_reason(cov["pending"][0])
    assert "was built, but QA found the step incomplete" in plain
    assert "Retrying" in plain
    # The task stores this sentence, and the supervisor re-reads it to retry.
    assert is_retryable_reason(plain)

    review = step_review_section(parsed)
    assert "**Step review**" in review
    assert "incomplete" in review
    assert "ConfidenceBadge" in review


def test_safe_qa_stays_covered():
    from services.plan_artifact import compute_plan_coverage
    from services.plan_build_qa import apply_blocked_qa_skips

    parsed = {
        "changes_by_file": {
            "a.py": {
                "filename": "a.py",
                "changes": [{
                    "id": "c1",
                    "symbol": {"name": "main"},
                    "new_code": "x",
                    "original_code": "y",
                    "qa_result": {"verdict": "safe", "qa_score": 9, "summary": "ok"},
                }],
            },
        },
        "skipped_changes": [],
    }
    assert apply_blocked_qa_skips(parsed) == []
    cov = compute_plan_coverage(
        [{"filename": "a.py", "symbol": "main"}],
        parsed,
    )
    assert {"filename": "a.py", "symbol": "main"} in cov["covered"]
    assert not cov["pending"]


def test_existing_coverage_cases_unchanged_without_qa_skip():
    """A normal produced key with an unrelated skip on another symbol stays covered."""
    from services.plan_artifact import compute_plan_coverage

    cov = compute_plan_coverage(
        [{"filename": "a.py", "symbol": "main"}],
        {
            "changes_by_file": {
                "a.py": {
                    "filename": "a.py",
                    "changes": [{"symbol": {"name": "main"}, "new_code": "x", "original_code": "y"}],
                },
            },
            "skipped_changes": [{
                "filename": "a.py", "symbol": "other", "reason": "timed out",
            }],
        },
    )
    assert {"filename": "a.py", "symbol": "main"} in cov["covered"]
