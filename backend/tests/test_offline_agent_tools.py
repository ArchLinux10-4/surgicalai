"""Images, screenshot, spreadsheets, code search and blocked, for the large models."""
from __future__ import annotations

import asyncio
import base64
import io
import json

import pytest

from services.offline import offline_tools as ot

from tests.test_offline_tools import _settings, _start_fake_ollama

_MUSE = "muse-glimmer-1.5:30b-q4_K"


def _png(fmt="PNG") -> str:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(out, format=fmt)
    return base64.b64encode(out.getvalue()).decode()


def _image_file(name="shot.png", fmt="PNG"):
    return {"filename": name, "file_type": "image",
            "content": f"data:image/{fmt.lower()};base64,{_png(fmt)}"}


def _call(tool, /, **args):
    return {"function": {"name": tool, "arguments": args}}


def _reply(*calls, content=""):
    message = {"content": content}
    if calls:
        message["tool_calls"] = list(calls)
    return [{"message": message, "done": True, "done_reason": "stop"}]


def _run(monkeypatch, rounds, *, model=_MUSE, mode="ask", files=(), request="look",
         inbox=None, answer_with=None, repo=None):
    srv, base = _start_fake_ollama(rounds)
    _settings(monkeypatch, architect_model=f"ollama:{model}", ollama_base_url=base)
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _sid: repo)
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: False)
    payloads = []
    real = ot.ollama_stream_chunks

    def _record(payload, url, **kwargs):
        payloads.append(payload)
        return real(payload, url, **kwargs)

    monkeypatch.setattr(ot, "ollama_stream_chunks", _record)

    async def _drive():
        queue = asyncio.Queue() if inbox else None
        events = []
        async for line in ot.run_local_tool_loop(
            mode=mode, messages=[{"role": "user", "content": request}],
            session_files=list(files), session_id="s1", user_id="u1", client_inbox=queue,
        ):
            event = json.loads(line[6:])
            events.append(event)
            if event.get("type") == "app_capture_approval_needed":
                asyncio.get_running_loop().call_later(
                    0.05, queue.put_nowait, {"type": "app_capture_cli_response", **answer_with})
        return events

    events = asyncio.run(_drive())
    srv.shutdown()
    return events, payloads


def _names(payload):
    return {t["function"]["name"] for t in payload.get("tools") or []}


def _text(events):
    return "".join(e.get("content", "") for e in events if e.get("type") == "token")


def test_attached_images_go_with_the_request(monkeypatch):
    _events, payloads = _run(monkeypatch, [_reply(content="red")],
                             files=[_image_file(), _image_file("b.webp", "WEBP")])
    user = [m for m in payloads[0]["messages"] if m["role"] == "user"][-1]
    assert "shot.png" in user["content"] and len(user["images"]) == 2
    assert all(base64.b64decode(i).startswith(b"\x89PNG") for i in user["images"])


def test_small_models_get_no_images_and_no_extra_tools(monkeypatch):
    _events, payloads = _run(monkeypatch, [_reply(content="ok")], model="qwen2.5-coder:7b",
                             files=[_image_file()], inbox=True)
    assert not any(m.get("images") for m in payloads[0]["messages"])
    assert not _names(payloads[0]) & {"screenshot_app", "report_blocked", "find_callers"}


def test_an_image_in_the_open_folder_is_shown_to_the_model(monkeypatch, tmp_path):
    (tmp_path / "logo.png").write_bytes(base64.b64decode(_png()))
    _events, payloads = _run(
        monkeypatch,
        [_reply(_call("request_repo", tool="read_repo_file", path="logo.png")),
         _reply(content="red")],
        repo={"root_path": str(tmp_path), "user_id": "u1", "id": "r1"})
    result = next(m for m in payloads[1]["messages"] if m["role"] == "tool")
    assert "image attached" in result["content"]
    assert payloads[1]["messages"][-1]["images"]


def test_a_folder_image_outside_the_root_is_refused(monkeypatch, tmp_path):
    from services.ask_file_images import RequestedImages
    from services.offline.offline_agent_tools import read_folder_image
    monkeypatch.setattr("services.repo_tools.session_repo",
                        lambda _s: {"root_path": str(tmp_path), "user_id": "u1"})
    body = json.dumps({"tool": "read_repo_file", "path": "../x.png"})
    requested = RequestedImages()
    assert "could not be read" in read_folder_image(body, "s", "u1", requested)
    assert "not available" in read_folder_image(body, "s", "other", requested)
    assert requested.take() == []


@pytest.mark.parametrize("action,expected", [("approve", True), ("reject", False)])
def test_screenshot_waits_for_approval(monkeypatch, action, expected):
    events, payloads = _run(
        monkeypatch, [_reply(_call("screenshot_app")), _reply(content="done")],
        inbox=True, answer_with={"action": action, "image_jpeg_b64": _png("JPEG")})
    assert "screenshot_app" in _names(payloads[0])
    assert any(e.get("type") == "app_capture_approval_needed" for e in events)
    assert bool(payloads[1]["messages"][-1].get("images")) is expected


def test_no_screenshot_tool_without_an_approval_channel(monkeypatch):
    _events, payloads = _run(monkeypatch, [_reply(content="ok")])
    assert "screenshot_app" not in _names(payloads[0])


def test_report_blocked_ends_the_turn(monkeypatch):
    events, payloads = _run(monkeypatch, [_reply(_call("report_blocked", reason="no schema"))])
    assert "Blocked: no schema" in _text(events)
    assert len(payloads) == 1


def test_code_search_reads_attached_files(monkeypatch):
    files = [{"filename": "a.py", "content": "def go():\n    return 1\n\nx = go()\n"}]
    _events, payloads = _run(
        monkeypatch,
        [_reply(_call("find_callers", name="go"),
                _call("get_lines", filename="a.py", start=1, end=2)),
         _reply(content="done")],
        files=files)
    callers, lines = [m["content"] for m in payloads[1]["messages"] if m["role"] == "tool"]
    assert "x = go()" in callers
    assert "return 1" in lines


@pytest.mark.parametrize("mode,writes", [("ask", False), ("edit", True)])
def test_spreadsheets_are_read_only_in_ask(monkeypatch, mode, writes):
    seen = []

    def _sheet(session_id, parsed, *, turn_key="", read_only=False):
        seen.append(read_only)
        return "3 rows"

    monkeypatch.setattr("services.sheet_tools.run_sheet_action", _sheet)
    monkeypatch.setattr("services.offline.offline_agent_tools.offers_sheet", lambda *_a: True)
    events, payloads = _run(
        monkeypatch,
        [_reply(_call("request_sheet", action="transform", file="d.csv", sql="x")),
         _reply(content="done")],
        mode=mode, request="summarise the csv")
    schema = next(t["function"] for t in payloads[0]["tools"]
                  if t["function"]["name"] == "request_sheet")
    assert ("transform" in schema["parameters"]["properties"]["action"]["enum"]) is writes
    assert seen == [not writes]
    assert any(e.get("type") == "session_files_refresh" for e in events) is writes


# ── Offline browser ──────────────────────────────────────────────────────────

class _Bridge:
    connected = True

    def __init__(self):
        self.ops = []

    async def call(self, cmd, timeout=10.0, **args):
        assert cmd == "agentLocal", "the user's own tabs must never be touched"
        self.ops.append((args["op"], args.get("url", ""), args["blocked_ports"]))
        status = {"url": "http://localhost:3000/", "title": "t", "console": []}
        if args["op"] == "capture":
            return {"data": _png("JPEG"), "status": status}
        if args["op"] == "eval":
            return {"value": {"ready": "complete", "lines": ["e1 button Save"]}, "status": status}
        return {"status": status}


@pytest.fixture
def bridge(monkeypatch):
    fake = _Bridge()
    from services.inapp_browser_native import native
    monkeypatch.setattr(native, "bridge", fake)
    monkeypatch.setattr("services.browser_agent.gate.browser_agent_available", lambda *_a: True)
    return fake


def test_no_browser_tools_without_the_mac_app(monkeypatch):
    _events, payloads = _run(monkeypatch, [_reply(content="ok")], mode="edit")
    assert not _names(payloads[0]) & {"read_browser", "use_browser"}


@pytest.mark.parametrize("mode,expected", [
    ("ask", {"read_browser"}), ("edit", {"read_browser", "use_browser"})])
def test_ask_can_only_read_the_browser(monkeypatch, bridge, mode, expected):
    _events, payloads = _run(monkeypatch, [_reply(content="ok")], mode=mode)
    assert _names(payloads[0]) & {"read_browser", "use_browser"} == expected


def test_reading_a_localhost_page_returns_text_and_picture(monkeypatch, bridge):
    _events, payloads = _run(
        monkeypatch,
        [_reply(_call("read_browser", url="localhost:3000")), _reply(content="ok")])
    result = next(m for m in payloads[1]["messages"] if m["role"] == "tool")
    assert "e1 button Save" in result["content"]
    assert payloads[1]["messages"][-1]["images"]
    navigate = next(op for op in bridge.ops if op[0] == "navigate")
    assert navigate[1] == "http://localhost:3000" and {18765, 47321, 11434} <= set(navigate[2])


@pytest.mark.parametrize("url", [
    "https://example.com", "http://192.168.1.4:3000", "http://localhost:11434/api/pull",
    "http://127.0.0.1:47321/", "http://localhost.evil.com/"])
@pytest.mark.parametrize("tool", ["read_browser", "use_browser"])
def test_the_browser_never_leaves_this_computer(monkeypatch, bridge, tool, url):
    args = {"url": url} if tool == "read_browser" else {"action": "navigate", "url": url}
    _events, payloads = _run(
        monkeypatch, [_reply(_call(tool, **args)), _reply(content="ok")], mode="edit")
    result = next(m for m in payloads[1]["messages"] if m["role"] == "tool")
    assert "only opens pages on this computer" in result["content"]
    assert not any(op == "navigate" for op, _u, _b in bridge.ops)
