"""A fence with no plan prose must not replace a saved plan that has one."""
from services.plan_artifact import (
    load_session_plan,
    persist_plan_from_assistant_text,
    plan_body_present,
    latest_plan_run,
)
from tests.test_plan_coverage import CLAUDE_STYLE, plan_db  # noqa: F401
from tests.test_tool_markup import BROKEN_FIRST_REPLY, LEAD_IN

FENCE_ONLY = """```implementation_plan
{"steps": [{"filename": "app.py", "symbol": "main", "description": "Add banner"}]}
```
"""

HEADING_IN_FENCE = """```python
# title inside a comment
```
```implementation_plan
{"steps": [{"filename": "app.py", "symbol": "main", "description": "Add banner"}]}
```
"""


def test_plan_body_present_needs_a_heading_outside_fences():
    assert plan_body_present(CLAUDE_STYLE)
    assert not plan_body_present(FENCE_ONLY)
    assert not plan_body_present(HEADING_IN_FENCE)
    assert not plan_body_present(LEAD_IN)


def test_fence_only_keeps_a_ready_plan_with_a_body(plan_db):
    sid = plan_db["sid"]
    first = persist_plan_from_assistant_text(sid, CLAUDE_STYLE)
    before = load_session_plan(sid)
    ev = persist_plan_from_assistant_text(sid, FENCE_ONLY, keep_existing_body=True)
    after = load_session_plan(sid)
    assert ev["type"] == "plan_unchanged"
    assert ev["reason"] == "no_plan_body"
    assert after["markdown"] == before["markdown"]
    assert after["version"] == before["version"]
    assert latest_plan_run(sid)["run_id"] == first["run_id"]
    assert [t["id"] for t in latest_plan_run(sid)["tasks"]] == [
        t["id"] for t in first["tasks"]
    ]


def test_default_still_replaces_with_a_fence_only_reply(plan_db):
    sid = plan_db["sid"]
    persist_plan_from_assistant_text(sid, CLAUDE_STYLE)
    ev = persist_plan_from_assistant_text(sid, FENCE_ONLY)
    assert ev["type"] == "plan_updated"
    assert ev["markdown"].strip() == FENCE_ONLY.strip()


def test_first_plan_may_be_fence_only(plan_db):
    ev = persist_plan_from_assistant_text(
        plan_db["sid"], FENCE_ONLY, keep_existing_body=True,
    )
    assert ev["type"] == "plan_ready"


def test_dangling_tool_markup_is_not_stored(plan_db):
    text = BROKEN_FIRST_REPLY + "\n\n" + CLAUDE_STYLE
    ev = persist_plan_from_assistant_text(plan_db["sid"], text)
    assert "<repo_request>" not in ev["markdown"]
    assert "</parameter>" not in ev["markdown"]
    assert "## Overview" in ev["markdown"]
