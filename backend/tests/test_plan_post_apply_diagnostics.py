"""Post-apply diagnostics override even matching produced steps."""
import asyncio

import pytest

from services import plan_artifact as plans, plan_build_qa as qa


@pytest.mark.parametrize("marker", ["already", "no-op", "noop", "no change", "unchanged"])
def test_compiler_diagnostics_survive_coverage_and_task_storage(monkeypatch, marker):
    step = {"filename": "src/a.ts", "symbol": "A.main"}
    reason = f"Compiler diagnostics: symbol not found; {marker}"
    parsed = {
        "changes_by_file": {"src/a.ts": {"changes": [{"symbol": "main"}]}},
        "skipped_changes": [{"filename": "a.ts", "symbol": "main", "reason": reason}],
    }
    coverage = plans.compute_plan_coverage([step], parsed)
    assert not coverage["covered"] and not coverage["skipped"]
    assert coverage["pending"] == [{**step, "reason": reason}]
    task = {**step, "id": "t", "source": "plan", "status": "done"}
    monkeypatch.setattr(plans, "list_tasks", lambda *_: [task])
    monkeypatch.setattr(plans, "update_task", lambda *a, **kw: None)
    plans.apply_segment_coverage("s", "r", coverage, {("src/a.ts", "a.main")})
    assert task["status"] == "pending"
    assert task["result_summary"] == reason
    assert plans.is_retryable_reason(task["result_summary"])


def test_unchanged_stop_handler_does_not_mean_step_complete():
    step = {"filename": "MobileChatPanel.tsx", "symbol": "MobileChatPanel"}
    issues = {
        "logic_errors": ["`handleStopClick` is inside this symbol and unchanged. " * 6,
                         "Refresh after stopping."],
        "type_errors": ["Missing title.", "Invalid return type."],
        "import_issues": ["Missing import."],
        "downstream_risks": ["Sidebar remains stale."],
        "plan_deviation": "Stop path not covered.",
    }
    change = {"symbol": {"name": step["symbol"]}, "qa_result": {"verdict": "blocked", **issues}}
    parsed = {"changes_by_file": {step["filename"]: {"changes": [change]}}}
    [skip] = qa.apply_blocked_qa_skips(parsed)
    for values in issues.values():
        for issue in values if isinstance(values, list) else [values]:
            assert issue.strip() in skip["reason"]
    coverage = plans.compute_plan_coverage([step], parsed)
    assert not coverage["covered"]
    assert coverage["pending"] == [skip]
    assert plans.is_retryable_reason(plans.plain_skip_reason(skip))


@pytest.mark.parametrize("promoted", [False, True])
def test_creation_review_and_bounded_sibling_context(monkeypatch, promoted):
    seen = {}

    async def review(**kwargs):
        seen[kwargs["symbol_path"]] = kwargs
        if kwargs["symbol_path"] == "make":
            return {"verdict": "blocked", "type_errors": ["Type unchanged."]}
        return {"verdict": "safe"}

    monkeypatch.setattr("database.get_setting", lambda *_: "1")
    monkeypatch.setattr("services.pipeline.run_qa_agent", review)
    step = {"filename": "factory.ts", "symbol": "make", "description": "Return a Widget."}
    created = {"filename": "factory.ts", "content": "function make() {}", "summary": "Create factory"}
    parsed = {
        "new_files": [created],
        "changes_by_file": {"main.ts": {"changes": [
            {"symbol": f"edit{i}", "original_code": "old", "new_code": f"use{i}();" + "x" * 9000}
            for i in range(6)
        ]}},
    }
    if promoted:
        parsed["plan_created_steps"] = [step]
    else:
        step["action"] = "create"
    assert asyncio.run(qa.run_segment_qa("s", "u", parsed, steps=[step])) == 7
    call = seen["make"]
    assert call["original_code"] == "" and call["new_code"] == created["content"]
    assert step["description"] in call["user_request"]
    assert "use0();" in call["same_run_context"]
    assert created["content"] not in call["same_run_context"]
    assert all(len(k["same_run_context"]) <= 8000 for k in seen.values())
    assert "use0();" not in seen["edit0"]["same_run_context"]
    assert created["content"] in seen["edit0"]["same_run_context"]
    assert created["qa_result"]["verdict"] == "blocked"
    [skip] = qa.apply_blocked_qa_skips(parsed)
    assert skip["symbol"] == "make"
    assert plans.compute_plan_coverage([step], parsed)["pending"] == [skip]
    assert "`make` in `factory.ts`: n/a, incomplete — Type unchanged." in qa.step_review_section(parsed)
