"""Agent planner truncation is logged and surfaced in the preamble."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest


def test_max_agent_tasks_constant():
    from services.task_planner import MAX_AGENT_TASKS
    assert MAX_AGENT_TASKS == 12


def test_plan_tasks_truncates_and_notifies(monkeypatch):
    import json
    from services import task_planner as tp

    tasks = [{"title": f"t{i}", "detail": f"d{i}", "kind": "code"} for i in range(15)]
    raw = json.dumps({"preamble": "Here is the plan.", "tasks": tasks})

    class _Resp:
        content = [SimpleNamespace(type="text", text=raw)]
        stop_reason = "end_turn"
        usage = SimpleNamespace(output_tokens=100)

    class _Client:
        class messages:
            @staticmethod
            async def create(**kwargs):
                return _Resp()

    monkeypatch.setattr(tp, "_get_anthropic_key", lambda uid: "k")
    monkeypatch.setattr(tp, "get_setting", lambda k, d=None: "claude-sonnet-5")
    monkeypatch.setattr(tp, "_is_claude_model", lambda m: True)
    logs = []
    monkeypatch.setattr(tp, "_dlog", lambda ev, **kw: logs.append((ev, kw)))
    monkeypatch.setattr("anthropic.AsyncAnthropic", lambda **kw: _Client())
    monkeypatch.setattr(
        "services.usage_context.set_usage_context",
        lambda *a, **k: None,
        raising=False,
    )

    result = asyncio.run(tp.plan_tasks("make a task list", [{"filename": "a.py"}, {"filename": "b.py"}]))
    assert len(result["tasks"]) == 12
    assert "15" in result["preamble"]
    assert "12" in result["preamble"]
    assert any(ev == "task_planner_truncated" for ev, _ in logs)


def test_plan_tasks_passes_all_filenames(monkeypatch):
    from services import task_planner as tp

    seen = {}

    class _Resp:
        content = [SimpleNamespace(type="text", text='{"preamble":"ok","tasks":[{"title":"t","detail":"d","kind":"code"}]}')]
        stop_reason = "end_turn"
        usage = SimpleNamespace(output_tokens=10)

    class _Client:
        class messages:
            @staticmethod
            async def create(**kwargs):
                seen["user"] = kwargs["messages"][0]["content"]
                return _Resp()

    monkeypatch.setattr(tp, "_get_anthropic_key", lambda uid: "k")
    monkeypatch.setattr(tp, "get_setting", lambda k, d=None: "claude-sonnet-5")
    monkeypatch.setattr(tp, "_is_claude_model", lambda m: True)
    monkeypatch.setattr(tp, "_dlog", lambda *a, **k: None)
    monkeypatch.setattr("anthropic.AsyncAnthropic", lambda **kw: _Client())
    monkeypatch.setattr(
        "services.usage_context.set_usage_context",
        lambda *a, **k: None,
        raising=False,
    )

    names = [f"f{i}.py" for i in range(30)]
    files = [{"filename": n} for n in names]
    asyncio.run(tp.plan_tasks("make a task list", files))
    for n in names:
        assert n in seen["user"]
