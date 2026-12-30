"""Several tool calls in one reply, split over chunks, all run in order."""
from __future__ import annotations

import asyncio
import json

from services.offline import offline_client as oc
from services.offline import offline_tools as ot

from tests.test_offline_tools import _collect, _settings, _start_fake_ollama

_MODEL = "muse-glimmer-1.5:30b-q4_K"


def _call(name, **args):
    return {"function": {"name": name, "arguments": args}}


def _chunk(*calls, done=False, **message):
    msg = dict(message)
    if calls:
        msg["tool_calls"] = list(calls)
    return {"message": msg, "done": done, **({"done_reason": "stop"} if done else {})}


def _run(monkeypatch, rounds, *, mode="ask", session_files=None, request="look"):
    srv, base = _start_fake_ollama(rounds)
    _settings(monkeypatch, architect_model=f"ollama:{_MODEL}", ollama_base_url=base)
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _sid: None)
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: False)
    payloads = []
    real = ot.ollama_stream_chunks

    def _record(payload, url, **kwargs):
        payloads.append(payload)
        return real(payload, url, **kwargs)

    monkeypatch.setattr(ot, "ollama_stream_chunks", _record)
    lines = asyncio.run(_collect(ot.run_local_tool_loop(
        mode=mode, messages=[{"role": "user", "content": request}],
        session_files=session_files or [], session_id="s1", user_id="u1",
    )))
    srv.shutdown()
    return lines, payloads


def test_calls_in_separate_chunks_stay_separate(monkeypatch):
    srv, base = _start_fake_ollama([[
        _chunk(_call("request_file", filename="a.py")),
        _chunk(_call("request_file", filename="b.py")),
        _chunk(done=True),
    ]])
    chunks = list(ot.ollama_stream_chunks({"model": "m"}, base))
    srv.shutdown()
    calls = [c for chunk in chunks for c in (chunk.choices[0].delta.tool_calls or [])]
    assert [c.index for c in calls] == [0, 1]
    assert len({c.id for c in calls}) == 2
    assert [json.loads(c.function.arguments) for c in calls] == [{"filename": "a.py"}, {"filename": "b.py"}]


def test_every_read_request_of_a_round_is_answered_in_order(monkeypatch):
    asked = []

    def _dispatch(tag, body, **kwargs):
        asked.append(str(body))
        return f"result {len(asked)}"

    monkeypatch.setattr("services.grok_ask_plan_native._dispatch_context_request", _dispatch)
    _lines, payloads = _run(monkeypatch, [
        [
            _chunk(thinking="need both files"),
            _chunk(_call("request_file", filenames=["a.py"]), content="Reading."),
            _chunk(_call("request_file", filenames=["b.py"])),
            _chunk(done=True),
        ],
        [_chunk(content="done", done=True)],
    ], session_files=[{"filename": "a.py", "content": "x"}, {"filename": "b.py", "content": "y"}])
    assert len(asked) == 2 and "a.py" in asked[0] and "b.py" in asked[1]
    second = payloads[1]["messages"]
    assistant = next(m for m in second if m.get("tool_calls"))
    assert assistant["thinking"] == "need both files"
    assert [c["function"]["arguments"]["filenames"] for c in assistant["tool_calls"]] == [["a.py"], ["b.py"]]
    results = [m for m in second if m["role"] == "tool"]
    assert [m["content"] for m in results] == ["result 1", "result 2"]


def test_each_new_file_gets_its_own_result(monkeypatch):
    lines, payloads = _run(monkeypatch, [
        [
            _chunk(_call("write_new_file", filename="ok.py", content="x = 1")),
            _chunk(_call("write_new_file", filename="../bad.py", content="x = 2")),
            _chunk(_call("write_new_file", filename="ok2.py", content="x = 3")),
            _chunk(done=True),
        ],
        [_chunk(content="done", done=True)],
    ], mode="edit", request="create two new files")
    results = [m["content"] for m in payloads[1]["messages"] if m["role"] == "tool"]
    assert results[0] == results[2] == "New file recorded."
    assert "unsafe filename" in results[1]
    smart = next(json.loads(ln[6:]) for ln in lines if '"smart_result"' in ln)
    assert [f["filename"] for f in json.loads(smart["content"])["new_files"]] == ["ok.py", "ok2.py"]


def test_trimming_counts_thinking_and_images_and_keeps_the_real_request():
    messages = [
        {"role": "system", "content": "S" * 4000},
        {"role": "user", "content": "the request"},
        {"role": "assistant", "content": "", "thinking": "t" * 20000},
        {"role": "tool", "content": "r" * 100},
        {"role": "user", "content": "[image]", "images": ["aGk="], "injected": True},
        {"role": "assistant", "content": "next"},
        {"role": "tool", "content": "last"},
    ]
    out = oc.protect_system_prompt(messages, 4096)
    assert out[0]["content"] == "S" * 4000
    assert any(m["content"] == "the request" for m in out)
    assert not any(m.get("thinking") for m in out)
    assert "injected" not in ot.to_ollama_messages(out)[-3]
