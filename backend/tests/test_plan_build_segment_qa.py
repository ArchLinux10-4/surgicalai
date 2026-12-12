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
