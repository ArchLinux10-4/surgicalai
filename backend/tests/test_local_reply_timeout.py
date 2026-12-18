"""A local action can finish even when the following model turn times out."""
import json
from types import SimpleNamespace

import pytest

from loop_harness import _run, _text_events, _tokens, tool_turn
from services.local_exec import local_result_status, render_local_timeout
from services.pipeline import natural_pipeline


async def _replay(monkeypatch, results, *, timeout=True, elapsed=478.3, partial=False):
    # Exercise real native tool translation, dispatch, deadline and SSE assembly.
    # Replace the model, local execution and clock; never run a user's commands.
    now = 1000.0
    monkeypatch.setattr(natural_pipeline, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr("services.local_exec.local_available", lambda *a: True)
    calls = []

    async def resolve(*args, **kwargs):
        nonlocal now
        result = results[len(calls)]
        calls.append(args[0])
        if len(calls) == len(results):
            now += elapsed
        if result is None:
            yield {"type": "local_done", "run": False, "note": "Command refused."}
            return
        yield {"type": "local_cli", "stdout": "private output", "exit_code": result.get("exit_code")}
        yield {"type": "local_done", "run": True, "out": result, "note": "private output"}

    monkeypatch.setattr("services.local_exec.resolve_local_call", resolve)

    requests = []

    def respond(**kwargs):
        nonlocal now
        n = len(requests)
        requests.append(kwargs)
        if n < len(results):
            yield {"type": "response.output_item.done", "item": {
                "type": "function_call", "name": "run_local", "call_id": f"local_{n}",
                "arguments": json.dumps({"action": "exec", "command": f"ls sample-{n}"}),
            }}
        else:
            if partial:
                yield {"type": "response.output_text.delta", "delta": "The first check passed."}
            if timeout:
                now += 3.6 if results else 481.9
            yield {"type": "response.output_text.delta", "delta": "Here is the final answer."}
        yield {"type": "response.completed", "response": SimpleNamespace(output=[], status="completed")}

    logs = []
    client = SimpleNamespace(responses=SimpleNamespace(create=respond))
    request = "Create the document and check it." if timeout else "What files are in this folder?"
    _, events = await _run(
        monkeypatch, request, [], client=client, family="gpt",
        settings={"architect_model": "gpt-6.2-sol"}, logs=logs,
    )
    assert len(calls) == len(results)
    assert len(requests) == len(results) + (elapsed < 480)
    assert sum(e["type"] == "done" for e in events) == 1
    assert sum(e["type"] == "local_cli" for e in events) == sum(r is not None for r in results)
    return _tokens(events), logs


@pytest.mark.asyncio
async def test_completed_local_commands_then_empty_final_turn(monkeypatch):
    success = {"exit_code": 0, "complete": True, "stdout": "private output"}
    text, logs = await _replay(monkeypatch, [success] * 3)
    assert any(name == "agent_turn_start" and data["elapsed_s"] == 478.3 for name, data in logs)
    assert any(name == "streaming_deadline_abort_gpt" and data["text_len"] == 0
               and data["reason"] == "phase_deadline" for name, data in logs)
    assert "produce code changes" not in text, text
    assert "final reply timed out" in text and "last 3 local commands" in text
    assert "exit code 0" in text and "before retrying" in text
    assert "private output" not in text and "sample-" not in text
    assert not any(name == "starvation_total_failure" for name, _ in logs)


@pytest.mark.asyncio
async def test_mixed_results_and_no_blind_retry(monkeypatch):
    good = {"exit_code": 0, "complete": True}
    text, logs = await _replay(monkeypatch, [good, None, {"exit_code": 1}, good, good])
    dispatched = [d for name, d in logs if name == "agent_tool_dispatch_end" and d["kind"] == "local"]
    assert [d["ok"] for d in dispatched] == [True, False, False, True, True]
    assert [d["local_status"] for d in dispatched] == ["zero", "not_run", "nonzero", "zero", "zero"]
    assert "last 2 local commands" in text and "1 returned a nonzero code, 1 did not run" in text
    assert "can't confirm the whole task" in text
    assert [data["actions"] for name, data in logs if name == "local_reply_timeout"] == [5]


@pytest.mark.asyncio
@pytest.mark.parametrize("result, phrase", [
    ({"exit_code": 1, "complete": True, "stdout": "exit 0"}, "nonzero"),
    ({"exit_code": 0, "complete": False}, "incomplete"),
    ({"timed_out": True, "exit_code": None}, "command also timed out"),
    ({"error": "private output"}, "couldn't verify"),
    (None, "No requested local actions ran"),
])
async def test_unsuccessful_last_action(monkeypatch, result, phrase):
    text, logs = await _replay(monkeypatch, [result])
    assert [d["ok"] for name, d in logs if name == "agent_tool_dispatch_end"] == [False]
    assert phrase in text and "reported success" not in text
    assert "private output" not in text and "Attaching" not in text


@pytest.mark.asyncio
async def test_timeout_between_turns(monkeypatch):
    text, logs = await _replay(monkeypatch, [{"exit_code": 0, "complete": True}], elapsed=481)
    assert any(name == "agent_loop_deadline_abort" for name, _ in logs)
    assert "last local command" in text and "exit code 0" in text


@pytest.mark.asyncio
async def test_no_local_work_keeps_existing_fallback(monkeypatch):
    text, _ = await _replay(monkeypatch, [])
    assert "produce code changes" in text and "This Mac" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [True, False])
async def test_never_replace_model_prose(monkeypatch, partial):
    text, _ = await _replay(monkeypatch, [{"exit_code": 0, "complete": True}],
                            timeout=partial, partial=partial)
    assert ("The first check passed." if partial else "Here is the final answer.") in text
    assert "final reply timed out" not in text


@pytest.mark.parametrize("out, expected", [
    ({"ok": True, "sha": "abc"}, "write"),
    ({"ok": True}, "unknown"),
    ({"conflict": True, "status": 409}, "conflict"),
    ({"exit_code": False, "complete": True}, "unknown"),
    ({"exit_code": None}, "unknown"),
    ({"exit_code": 0}, "unknown"),
    ({"exit_code": 0, "complete": True, "error": "error"}, "unknown"),
    ({"exit_code": 0, "complete": True, "incomplete_reason": "over_cap"}, "incomplete"),
    ({"exit_code": 0, "truncated": True}, "incomplete"),
    ({"entries": []}, "read"),
    ({"content": ""}, "read"),
    ({"content": "", "binary": True}, "unknown"),
])
def test_only_structured_results_count(out, expected):
    status = local_result_status({"run": True, "out": out, "note": "exit 0"})
    assert status == expected
    assert "reported success" not in render_local_timeout([status])


@pytest.mark.asyncio
async def test_tag_path_uses_real_resolver_and_output_limit(monkeypatch, tmp_path):
    from services import local_exec

    monkeypatch.setattr("database.USE_POSTGRES", False)
    monkeypatch.setattr(local_exec, "local_agent_enabled", lambda: True)
    monkeypatch.setattr(local_exec, "local_available", lambda *a: True)
    monkeypatch.setattr(local_exec, "load_allowlist", lambda *a: [])
    monkeypatch.setattr("services.repo_tools.session_repo", lambda *_: {"root_path": str(tmp_path)})
    now = 1000.0
    monkeypatch.setattr(natural_pipeline, "time", SimpleNamespace(time=lambda: now))

    def perform(state):
        nonlocal now
        now += 478.3
        return {"exit_code": 0, "stdout": "x" * (local_exec._OUTPUT_CAP + 1)}

    def final_turn():
        nonlocal now
        now += 3.6
        # Claude checks the clock after processing each delta. No prose arrived.
        yield from _text_events("")

    monkeypatch.setattr(local_exec, "_perform", perform)
    turn = tool_turn("", "<local_cli>", "\naction: exec\nls sample\n", "</local_cli>")
    _, events = await _run(monkeypatch, "Check the folder.", [turn, final_turn()])
    assert "incomplete" in _tokens(events) and "reported success" not in _tokens(events)
