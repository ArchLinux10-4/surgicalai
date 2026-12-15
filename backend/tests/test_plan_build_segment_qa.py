"""Segment QA writes the review onto the change after apply."""
import asyncio


def test_segment_qa_records_the_score(monkeypatch):
    from services import plan_build_qa

    async def _fake(**kwargs):
        return {"verdict": "safe", "qa_score": 9, "summary": "ok"}

    monkeypatch.setattr("services.pipeline.run_qa_agent", _fake)
    monkeypatch.setattr("database.get_setting", lambda k, d=None: "1" if k == "plan_build_qa" else (d or ""))
    parsed = {"changes_by_file": {"a.py": {"filename": "a.py", "changes": [
        {"original_code": "x = 1\n", "new_code": "x = 2\n", "description": "bump", "symbol": {"name": "x"}},
    ]}}}
    n = asyncio.run(plan_build_qa.run_segment_qa("s", "u", parsed, timeout_s=2))
    assert n == 1
    change = parsed["changes_by_file"]["a.py"]["changes"][0]
    assert change["qa_result"]["qa_score"] == 9
    assert change["confidence"] == 9


def test_segment_qa_off_leaves_the_change(monkeypatch):
    from services import plan_build_qa
    monkeypatch.setattr("database.get_setting", lambda k, d=None: "0" if k == "plan_build_qa" else (d or ""))
    parsed = {"changes_by_file": {"a.py": {"filename": "a.py", "changes": [
        {"original_code": "x = 1\n", "new_code": "x = 2\n"},
    ]}}}
    n = asyncio.run(plan_build_qa.run_segment_qa("s", "u", parsed))
    assert n == 0
    assert "qa_result" not in parsed["changes_by_file"]["a.py"]["changes"][0]


# ── session 5f3fb45a ────────────────────────────────────────────────────────
# FileChangeCard's plan step named five places. The builder edited one and wrote
# its own description: "Partial: only the expanded-row BlastRadius fix (step 3d)
# is applied ... Remaining sub-steps to apply once those regions are visible".
# Segment QA was given only that description as the CHANGE PLAN and no request,
# so it called the change "intentionally partial", left plan_deviation empty and
# scored it 7/10 safe. The QA prompt already says the CHANGE PLAN "is written by
# the same agent that wrote the code and can repeat its mistake" and checks
# against USER REQUEST when one is passed. This path never passed one.

def _parsed_partial():
    return {"changes_by_file": {"frontend/src/components/InlineDiffCard.tsx": {
        "filename": "frontend/src/components/InlineDiffCard.tsx",
        "changes": [{
            "original_code": "function FileChangeCard() {}\n",
            "new_code": "function FileChangeCard() { /* 3d only */ }\n",
            "description": "Partial: only the expanded-row BlastRadius fix (step 3d) is applied.",
            "symbol": {"name": "FileChangeCard"},
        }],
    }}}


def test_segment_qa_checks_the_change_against_the_plan_step(monkeypatch):
    from services import plan_build_qa

    seen = {}

    async def _fake(**kwargs):
        seen.update(kwargs)
        return {"verdict": "warning", "qa_score": 4, "summary": "partial"}

    monkeypatch.setattr("services.pipeline.run_qa_agent", _fake)
    monkeypatch.setattr("database.get_setting", lambda k, d=None: "1" if k == "plan_build_qa" else (d or ""))
    steps = [
        {"filename": "frontend/src/components/InlineDiffCard.tsx", "symbol": "ConfidenceBadge",
         "description": "other step"},
        {"filename": "frontend/src/components/InlineDiffCard.tsx", "symbol": "FileChangeCard",
         "description": "Add pure `summarizeFileReview` helper; wrap the toggle in a flex-wrap div; add strip"},
    ]
    parsed = _parsed_partial()
    asyncio.run(plan_build_qa.run_segment_qa("s", "u", parsed, steps=steps, timeout_s=2))

    assert "summarizeFileReview" in seen["user_request"]
    assert "wrap the toggle in a flex-wrap div" in seen["user_request"]
    assert "other step" not in seen["user_request"]
    # The builder's own words stay as the CHANGE PLAN; they are no longer the only spec.
    assert seen["change_description"].startswith("Partial:")


def test_segment_qa_without_steps_behaves_as_before(monkeypatch):
    from services import plan_build_qa

    seen = {}

    async def _fake(**kwargs):
        seen.update(kwargs)
        return {"verdict": "safe", "qa_score": 9, "summary": "ok"}

    monkeypatch.setattr("services.pipeline.run_qa_agent", _fake)
    monkeypatch.setattr("database.get_setting", lambda k, d=None: "1" if k == "plan_build_qa" else (d or ""))
    asyncio.run(plan_build_qa.run_segment_qa("s", "u", _parsed_partial(), timeout_s=2))
    assert not seen.get("user_request")
