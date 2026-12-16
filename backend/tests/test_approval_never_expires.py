"""Approval requests never expire; they end only on a decision or a closed connection."""
from __future__ import annotations

import asyncio
import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

import pytest  # noqa: E402

from services import aws_cli, cli_approval, git_cli, local_exec, mcp_client  # noqa: E402
from services.app_capture import runner as capture_runner  # noqa: E402
from services.browser_agent import runner as browser_runner  # noqa: E402


@pytest.fixture(autouse=True)
def fast_poll(monkeypatch):
    monkeypatch.setattr(cli_approval, "POLL_S", 0.02)


def _waiters():
    return [
        ("cli", lambda q: cli_approval.wait_cli_decision("cmd", q, "x_response"), "x_response"),
        ("local", lambda q: local_exec.wait_local_decision("cmd", q), "local_cli_response"),
        ("aws", lambda q: aws_cli.wait_aws_decision("cmd", q), "aws_cli_response"),
        ("git", lambda q: git_cli.wait_git_decision("cmd", "write", q), "git_cli_response"),
        ("mcp", lambda q: mcp_client.wait_mcp_decision(q), "mcp_call_response"),
        ("browser", lambda q: browser_runner.wait_browser_decision(q),
         browser_runner.RESPONSE_TYPE),
        ("capture", lambda q: capture_runner.wait_app_capture_decision(q),
         capture_runner.RESPONSE_TYPE),
    ]


@pytest.mark.parametrize("name,call,kind", _waiters(), ids=[w[0] for w in _waiters()])
def test_waits_past_old_limit_then_honors_the_answer(name, call, kind):
    async def go():
        inbox = asyncio.Queue()
        task = asyncio.create_task(call(inbox))
        await asyncio.sleep(0.3)  # many polls; the old limit would have been reached
        assert not task.done()
        await inbox.put({"type": kind, "action": "approve"})
        return await asyncio.wait_for(task, 2)

    assert asyncio.run(go())["action"] == "approve"


@pytest.mark.parametrize("name,call,kind", _waiters(), ids=[w[0] for w in _waiters()])
def test_closed_connection_ends_the_wait(name, call, kind):
    async def go():
        inbox = asyncio.Queue()
        task = asyncio.create_task(call(inbox))
        await asyncio.sleep(0.1)
        inbox.closed = True
        return await asyncio.wait_for(task, 2)

    assert asyncio.run(go())["action"] == "no_inbox"


def test_answer_sent_just_before_close_is_not_dropped():
    async def go():
        inbox = asyncio.Queue()
        task = asyncio.create_task(local_exec.wait_local_decision("cmd", inbox))
        await asyncio.sleep(0.1)
        await inbox.put({"type": "local_cli_response", "action": "reject"})
        inbox.closed = True
        return await asyncio.wait_for(task, 2)

    assert asyncio.run(go())["action"] == "reject"


def test_wait_time_is_recorded_for_deadlines():
    async def go():
        inbox = asyncio.Queue()
        task = asyncio.create_task(local_exec.wait_local_decision("cmd", inbox))
        await asyncio.sleep(0.25)
        await inbox.put({"type": "local_cli_response", "action": "approve"})
        await task
        return cli_approval.approval_wait_s(inbox)

    assert 0.2 <= asyncio.run(go()) < 2


def test_a_caller_can_still_bound_the_wait():
    out = asyncio.run(local_exec.wait_local_decision("cmd", asyncio.Queue(), timeout=0.1))
    assert out["action"] == "timeout"


def test_helpers_tolerate_inboxes_without_the_flags():
    class Bare:
        async def get(self):
            await asyncio.sleep(10)

    assert cli_approval.inbox_closed(Bare()) is False
    assert cli_approval.approval_wait_s(Bare()) == 0.0
    assert asyncio.run(cli_approval.poll_client_message(Bare(), None)) is None
