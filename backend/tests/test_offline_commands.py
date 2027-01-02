"""Offline commands and processes: what is offered, approved and sandboxed."""
from __future__ import annotations

import asyncio

import pytest

from services import local_exec, outside_access, process_cli
from services.offline import offline_sandbox


@pytest.fixture(autouse=True)
def not_the_mac_app(monkeypatch):
    """The sandbox-only rules. The Mac app's wider access is in test_outside_access."""
    monkeypatch.setattr(outside_access, "_on_mac", lambda: False)


def _collect(gen):
    async def run():
        return [e async for e in gen]
    return asyncio.run(run())


@pytest.fixture
def helper(monkeypatch):
    calls = []

    def call(endpoint, payload, timeout=120):
        calls.append((endpoint, payload))
        return {"exit_code": 0, "stdout": "ok", "stderr": "", "status": 200}

    monkeypatch.setattr(local_exec, "_call_helper", call)
    monkeypatch.setattr(local_exec, "local_helper_ready", lambda: True)
    monkeypatch.setattr(local_exec, "load_allowlist", lambda _u: [["npm", "test"]])
    monkeypatch.setattr(offline_sandbox, "helper_ready", lambda: True)
    monkeypatch.setattr(offline_sandbox, "protected_dirs", lambda: ["/state"])
    return calls


def _local(body, tmp_path, inbox=None, mode="edit"):
    return _collect(local_exec.resolve_local_call(
        body, mode, 0, inbox, root=str(tmp_path), force_enabled=True, offline=True))


def test_a_read_runs_sandboxed_and_cannot_write(helper, tmp_path):
    _local("action: exec\nls", tmp_path, mode="ask")
    endpoint, payload = helper[0]
    assert endpoint == "/exec-sandboxed"
    assert payload["writable"] is False
    assert payload["root"] == str(tmp_path)
    assert 11434 in payload["ports"] and payload["protect"] == ["/state"]


def test_saved_always_rules_do_not_apply(helper, tmp_path, monkeypatch):
    async def approve(command, inbox, timeout=None):
        return {"action": "approve", "command": command, "always": True}

    monkeypatch.setattr(local_exec, "wait_local_decision", approve)
    saved = []
    monkeypatch.setattr(local_exec, "save_allowlist", lambda *a: saved.append(a))
    events = _local("action: exec\nnpm test", tmp_path, inbox=object())
    card = events[0]
    assert card["type"] == "local_approval_needed" and card["allow_always"] is False
    assert helper[0][1]["writable"] is True
    assert not saved


def test_no_write_action_and_no_old_helper(helper, tmp_path, monkeypatch):
    done = _local("action: write\npath: a\n---\nx", tmp_path, inbox=object())[-1]
    assert done["note"] == local_exec.OFFLINE_NO_WRITE
    monkeypatch.setattr(offline_sandbox, "helper_ready", lambda: False)
    done = _local("action: exec\nls", tmp_path)[-1]
    assert done["note"] == local_exec.NO_SANDBOX_NOTE
    assert not helper


def test_process_input_only_to_sandboxed_processes(monkeypatch, tmp_path):
    monkeypatch.setattr(process_cli, "process_agent_tools_enabled", lambda: True)
    monkeypatch.setattr(process_cli.pm, "get_process_by_seq", lambda *_: {"command": "zsh"})
    events = _collect(process_cli.resolve_process_call(
        "input 1 curl example.com", "edit", 0, object(), root=str(tmp_path),
        sandbox=offline_sandbox.wrap_process))
    assert [e["type"] for e in events] == ["process_done"]
    assert events[0]["note"] == process_cli.UNSANDBOXED_INPUT_NOTE


def test_process_start_is_wrapped(monkeypatch, tmp_path):
    started = {}

    def start(session_id, user_id, argv, cwd, name="", root="", **kwargs):
        started.update(argv=argv, **kwargs)
        raise ValueError("stop here")

    async def approve(command, inbox, kind, timeout=None):
        return {"action": "approve", "command": command, "always": True}

    monkeypatch.setattr(process_cli, "process_agent_tools_enabled", lambda: True)
    monkeypatch.setattr(process_cli, "wait_cli_decision", approve)
    monkeypatch.setattr(process_cli, "load_allowlist", lambda _u: [["npm", "run"]])
    monkeypatch.setattr(process_cli.pm, "start", start)
    events = _collect(process_cli.resolve_process_call(
        "start npm run dev", "edit", 0, object(), root=str(tmp_path),
        sandbox=lambda argv, root: (["wrapper", *argv], {"TMPDIR": "/t/"})))
    assert events[0]["type"] == "process_approval_needed"
    assert events[0]["allow_always"] is False
    assert started["argv"] == ["wrapper", "npm", "run", "dev"]
    assert started["label"] == "sandboxed: npm run dev"
    assert started["extra_env"] == {"TMPDIR": "/t/"}


@pytest.mark.parametrize("model,mode,inbox,offered", [
    ("qwen3.8:27b", "edit", True, True),
    ("qwen3.8:27b", "ask", True, False),
    ("qwen3.8:27b", "edit", False, False),
    ("llama3:8b", "edit", True, False),
])
def test_who_gets_processes_and_git_writes(monkeypatch, model, mode, inbox, offered):
    from services.offline import offline_tools

    seen = {}

    def chunks(payload, *_a, **_k):
        seen["tools"] = {t["function"]["name"]: t["function"] for t in payload.get("tools") or []}
        seen["system"] = payload["messages"][0]["content"]
        raise RuntimeError("enough")

    monkeypatch.setattr(offline_tools, "ollama_stream_chunks", chunks)
    monkeypatch.setattr(offline_tools, "get_offline_config",
                        lambda: {"model": model, "base_url": "http://127.0.0.1:9"})
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _s: {"root_path": "/tmp/repo"})
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: True)
    monkeypatch.setattr("services.git_cli.git_agent_tools_enabled", lambda: True)
    monkeypatch.setattr("services.process_cli.process_agent_tools_enabled", lambda: True)
    monkeypatch.setattr(offline_sandbox, "backend_problem", lambda: "")

    # Every round fails: one retry, then the error is raised.
    with pytest.raises(RuntimeError, match="enough"):
        _collect(offline_tools.run_local_tool_loop(
            mode=mode, messages=[{"role": "user", "content": "run the tests"}], session_files=[],
            session_id="s1", user_id="u1", client_inbox=asyncio.Queue() if inbox else None))
    assert ("run_process" in seen["tools"]) is offered
    assert ("add, commit" in seen["system"]) is offered
    assert ("waits for the user to approve it" in seen["system"]) is offered
