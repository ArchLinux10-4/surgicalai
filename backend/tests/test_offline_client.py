from pipeline_source import pipeline_files, pipeline_source  # noqa: E402
import asyncio
import json
import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

import services.offline.offline_client as oc
from services.offline.offline_client import ThinkStripper, _strip_think, ollama_request_options
from services.offline.offline_prompts import (
    OFFLINE_ASK_SYSTEM,
    OFFLINE_CHAT_SYSTEM,
    OFFLINE_EDIT_SYSTEM,
    OFFLINE_UNRESTRICTED_HINT,
    offline_system,
)
from services.offline.ollama_models import is_uncensored


def _settings(monkeypatch, **vals):
    monkeypatch.setattr(
        oc,
        "get_setting",
        lambda k, d=None: vals.get(k, d if d is not None else ""),
    )


UNCENSORED = "hf.co/RootMonsteR/Qwen3-14B-Abliterated-GGUF:Q5_K_M"


def test_resolve_offline_model_architect_ollama_wins(monkeypatch):
    _settings(
        monkeypatch,
        architect_model=f"ollama:{UNCENSORED}",
        ollama_model="qwen2.5-coder:7b",
    )
    assert oc.resolve_offline_model() == UNCENSORED


def test_resolve_offline_model_cloud_falls_back(monkeypatch):
    _settings(
        monkeypatch,
        architect_model="gpt-5.6-luna",
        ollama_model="qwen2.5-coder:7b",
    )
    assert oc.resolve_offline_model() == "qwen2.5-coder:7b"


def test_resolve_offline_model_empty_architect_falls_back(monkeypatch):
    _settings(monkeypatch, architect_model="", ollama_model="qwen2.5-coder:7b")
    assert oc.resolve_offline_model() == "qwen2.5-coder:7b"


def test_strip_think_closed_and_unterminated():
    open_t, close_t = "<" + "think>", "</" + "think>"
    assert _strip_think(f"hello {open_t}secret{close_t} world") == "hello world"
    assert _strip_think(f"visible {open_t}cut off").strip() == "visible"


def test_think_stripper_split_across_chunks():
    s = ThinkStripper()
    assert s.feed("<thi") == ""
    assert s.feed("nk>hidden</th") == ""
    assert s.feed("ink>answer") == "answer"
    assert s.flush() == ""


def test_think_stripper_stray_close_tag():
    s = ThinkStripper()
    assert s.feed("</" + "think>\n\npong") == "pong"
    assert _strip_think("</" + "think>\n\npong").strip() == "pong"
    s2 = ThinkStripper()
    assert s2.feed("</th") == ""
    assert s2.feed("ink>\npong") == "pong"


def test_think_stripper_passthrough_and_trailing_lt():
    s = ThinkStripper()
    assert s.feed("plain text") == "plain text"
    s2 = ThinkStripper()
    assert s2.feed("before<") == "before"
    assert s2.flush() == "<"


def test_offline_system_prompts():
    assert offline_system("chat", "qwen2.5-coder:7b") == OFFLINE_CHAT_SYSTEM
    assert offline_system("edit", "qwen2.5-coder:7b") == OFFLINE_EDIT_SYSTEM
    assert offline_system("ask", "qwen2.5-coder:7b") == OFFLINE_ASK_SYSTEM
    assert offline_system("plan", "qwen2.5-coder:7b") == OFFLINE_ASK_SYSTEM
    hint = offline_system("chat", UNCENSORED)
    assert OFFLINE_UNRESTRICTED_HINT in hint
    assert is_uncensored("hf.co/RootMonsteR/Qwen3-14B-Abliterated-GGUF:Q4_K_M")
    assert not is_uncensored("qwen3:14b")


class _FakeResponse:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


class _RecordingClient:
    last_payload = None

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    async def post(self, url, json=None):
        _RecordingClient.last_payload = json
        return _FakeResponse(
            {
                "message": {"content": "ok"},
                "done_reason": "stop",
            }
        )


def test_ollama_chat_once_payload_no_think_for_7b(monkeypatch):
    _settings(
        monkeypatch,
        architect_model="ollama:qwen2.5-coder:7b",
        ollama_base_url="http://localhost:11434",
        ollama_num_ctx="16384",
    )
    monkeypatch.setattr(oc.httpx, "AsyncClient", _RecordingClient)
    asyncio.run(oc.ollama_chat_once([{"role": "user", "content": "hi"}]))
    p = _RecordingClient.last_payload
    assert "think" not in p
    assert p["options"]["num_ctx"] == 16384
    assert "num_predict" in p["options"]


def test_ollama_chat_once_payload_think_false_for_qwen3(monkeypatch):
    _settings(
        monkeypatch,
        architect_model=f"ollama:{UNCENSORED}",
        ollama_base_url="http://localhost:11434",
        ollama_num_ctx="16384",
    )
    monkeypatch.setattr(oc.httpx, "AsyncClient", _RecordingClient)
    asyncio.run(oc.ollama_chat_once([{"role": "user", "content": "hi"}]))
    p = _RecordingClient.last_payload
    assert p.get("think") is False


def test_ollama_request_options_qwen3(monkeypatch):
    _settings(monkeypatch, ollama_num_ctx="16384", offline_thinking="off")
    out = ollama_request_options("qwen3.8:27b")
    assert out == {"options": {"num_ctx": 32768}, "think": False}
    out7 = ollama_request_options("qwen2.5-coder:7b")
    assert "think" not in out7
    merged = ollama_request_options("qwen2.5-coder:7b", {"temperature": 0.3})
    assert merged["options"]["temperature"] == 0.3
    assert merged["options"]["num_ctx"] == 16384


def test_pipeline_wires_ollama_request_options():
    pipeline = pipeline_source()
    assert pipeline.count("ollama_request_options(") >= 1
    assert "iter_ollama_chat_chunks(" in pipeline
    client = (Path(__file__).resolve().parents[1] / "services" / "offline" / "offline_client.py").read_text()
    assert "def iter_ollama_chat_chunks" in client
    assert '"keep_alive": DEFAULT_KEEP_ALIVE' in client


def _with_synthetic_entry(monkeypatch):
    """A catalog row that pins context and sampling and refuses think. Not shipped."""
    import services.offline.ollama_models as om

    entry = om.CatalogModel(
        "synthetic-coder:30b", "Synthetic", "test only", 1.0,
        tools=True,
        sampling=(("temperature", 0.7), ("top_p", 0.8), ("repeat_penalty", 1.05)),
        num_ctx=32768,
        supports_think=False,
    )
    monkeypatch.setattr(om, "CATALOG", om.CATALOG + (entry,))
    return entry.id


def test_catalog_entry_can_pin_context_and_skip_think(monkeypatch):
    name = _with_synthetic_entry(monkeypatch)
    _settings(monkeypatch, ollama_num_ctx="16384")
    out = ollama_request_options(name)
    assert "think" not in out
    assert out["options"]["num_ctx"] == 32768
    _settings(monkeypatch, ollama_num_ctx="8192")
    custom = ollama_request_options(name)
    assert custom["options"]["num_ctx"] == 8192


def test_only_the_large_models_pin_context(monkeypatch):
    import services.offline.ollama_models as om

    assert {m.id for m in om.CATALOG if m.num_ctx} == {m.id for m in om.CATALOG if m.large}
    _settings(monkeypatch, ollama_num_ctx="16384")
    assert ollama_request_options("qwen3.8:27b")["options"]["num_ctx"] == 32768
    assert ollama_request_options(UNCENSORED)["options"]["num_ctx"] == 16384


@pytest.mark.parametrize("ram,expected", [(16.0, 65536), (32.0, 65536), (64.0, 131072), (None, 131072)])
def test_context_is_capped_on_small_macs(monkeypatch, ram, expected):
    _settings(monkeypatch, ollama_num_ctx="131072")
    monkeypatch.setattr(oc, "host_ram_gb", lambda: ram)
    assert oc.effective_num_ctx("qwen3.8:27b") == expected


def test_muse_unset_context_stays_at_the_catalog_default(monkeypatch):
    _settings(monkeypatch, ollama_num_ctx="16384", offline_context_window="0")
    monkeypatch.setattr(oc, "host_ram_gb", lambda: 48.0)
    assert oc.effective_num_ctx("muse-glimmer-1.5:30b-q4_K") == 32768


@pytest.mark.parametrize("ram,chosen,expected", [
    (48.0, "131072", 131072),
    (48.0, "1048576", 1048576),
    (32.0, "131072", 131072),
    (48.0, "8192", 32768),
    (48.0, "2000000", 1048576),
    (None, "524288", 524288),
])
def test_muse_context_clamps_to_the_model_ceiling(monkeypatch, ram, chosen, expected):
    _settings(monkeypatch, ollama_num_ctx="16384", offline_context_window=chosen)
    monkeypatch.setattr(oc, "host_ram_gb", lambda: ram)
    assert oc.effective_num_ctx("muse-glimmer-1.5:30b-q4_K") == expected


@pytest.mark.parametrize("model", ["qwen3.8:27b", "qwen4:35b-a3b-q4_K_M", UNCENSORED])
def test_picked_context_window_never_reaches_other_models(monkeypatch, model):
    monkeypatch.setattr(oc, "host_ram_gb", lambda: 48.0)
    _settings(monkeypatch, ollama_num_ctx="16384")
    default = oc.effective_num_ctx(model)
    _settings(monkeypatch, ollama_num_ctx="16384", offline_context_window="524288")
    assert oc.effective_num_ctx(model) == default


@pytest.mark.parametrize("model,chosen,chat,background", [
    ("qwen3.8:27b", "", "medium", False),
    ("qwen3.8:27b", "off", False, False),
    ("qwen3.8:27b", "high", "medium", False),
    ("qwen4:35b-a3b-q4_K_M", "", "low", False),
    ("qwen4:35b-a3b-q4_K_M", "medium", "low", False),
    ("muse-glimmer-1.5:30b-q4_K", "", "medium", "low"),
    ("muse-glimmer-1.5:latest", "off", "low", "low"),
    ("muse-glimmer-1.5:30b", "xhigh", "xhigh", "low"),
])
def test_thinking_level_per_model(monkeypatch, model, chosen, chat, background):
    _settings(monkeypatch, offline_thinking=chosen)
    assert ollama_request_options(model)["think"] == chat
    assert ollama_request_options(model, background=True)["think"] == background


def test_muse_rewrites_use_its_own_sampling_and_get_room_to_think(monkeypatch):
    _settings(monkeypatch, architect_model="ollama:muse-glimmer-1.5:30b-q4_K")
    monkeypatch.setattr(oc.httpx, "AsyncClient", _RecordingClient)
    asyncio.run(oc.ollama_chat_once([{"role": "user", "content": "hi"}], num_predict=500))
    opts = _RecordingClient.last_payload["options"]
    assert (opts["temperature"], opts["top_p"], opts["top_k"]) == (1.0, 0.95, 64)
    assert opts["num_predict"] == 500 + 2048
    assert _RecordingClient.last_payload["think"] == "low"


def test_unknown_qwen3_name_still_sends_think_false(monkeypatch):
    _settings(monkeypatch, ollama_num_ctx="16384")
    out = ollama_request_options("qwen3:custom-local")
    assert out.get("think") is False


def test_protect_system_prompt_keeps_instructions():
    system = "INSTRUCTIONS " + ("rule " * 40)
    bulky = "old " * 4000
    msgs = [
        {"role": "system", "content": system},
        {"role": "user", "content": bulky},
        {"role": "assistant", "content": bulky},
        {"role": "user", "content": "latest question"},
    ]
    out = oc.protect_system_prompt(msgs, 500)
    assert out[0]["content"].startswith("INSTRUCTIONS")
    assert out[-1]["content"] == "latest question"
    assert not any(m.get("content") == bulky for m in out)
    huge = "HEAD " + ("x" * 20000)
    trimmed = oc.protect_system_prompt(
        [{"role": "system", "content": huge}, {"role": "user", "content": "q"}],
        200,
    )
    assert trimmed[0]["content"].startswith("HEAD")
    assert "truncated to fit context" in trimmed[0]["content"]
    assert len(trimmed[0]["content"]) < len(huge)
    assert trimmed[1]["content"] == "q"


def test_protect_system_prompt_noop_when_it_fits_and_never_mutates_input():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
    ]
    out = oc.protect_system_prompt(msgs, 16384)
    assert out == msgs
    assert out is not msgs
    big = [
        {"role": "system", "content": "S" * 9000},
        {"role": "user", "content": "q"},
    ]
    before = json.dumps(big)
    oc.protect_system_prompt(big, 200)
    assert json.dumps(big) == before


def test_protect_system_prompt_never_orphans_tool_results():
    bulky = "z" * 6000
    msgs = [
        {"role": "system", "content": "INSTRUCTIONS"},
        {"role": "user", "content": "old ask"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "read_file"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": bulky},
        {"role": "assistant", "content": "old answer"},
        {"role": "user", "content": "current request"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "function": {"name": "read_file"}}]},
        {"role": "tool", "tool_call_id": "c2", "content": bulky},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c3", "function": {"name": "read_file"}}]},
        {"role": "tool", "tool_call_id": "c3", "content": bulky},
    ]
    out = oc.protect_system_prompt(msgs, 3000)
    assert out[0]["content"] == "INSTRUCTIONS"
    users = [m for m in out if m["role"] == "user"]
    assert [m["content"] for m in users] == ["current request"]
    call_ids = {
        tc["id"] for m in out if m.get("tool_calls") for tc in m["tool_calls"]
    }
    result_ids = {m["tool_call_id"] for m in out if m["role"] == "tool"}
    assert result_ids <= call_ids
    assert call_ids == {"c2", "c3"}
    assert not any(m["content"] == bulky for m in out if m["role"] == "tool" and m["tool_call_id"] == "c2")
    assert out[-1]["content"] == bulky


def test_protect_system_prompt_leaves_the_request_intact():
    request = "REQUEST " + ("r" * 30000)
    out = oc.protect_system_prompt(
        [{"role": "system", "content": "INSTRUCTIONS " + "x" * 9000}, {"role": "user", "content": request}],
        1000,
    )
    assert out[-1]["content"] == request
    assert out[0]["content"].startswith("INSTRUCTIONS")


def test_iter_ollama_chat_chunks_sends_keep_alive(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            return None

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            self.server.last_payload = body
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            self.wfile.write(b'{"message":{"content":"pong"},"done":true}\n')

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    _settings(monkeypatch, ollama_base_url=base, ollama_num_ctx="16384")

    async def _run(model):
        return [c async for c in oc.iter_ollama_chat_chunks(
            [{"role": "user", "content": "hi"}], model,
        )]

    try:
        chunks = asyncio.run(_run("qwen2.5-coder:7b"))
        payload = srv.last_payload
        assert chunks and chunks[0]["message"]["content"] == "pong"
        assert payload["keep_alive"] == "30m"
        assert "think" not in payload
        assert payload["options"]["num_ctx"] == 16384
        assert "temperature" not in payload["options"]

        asyncio.run(_run(_with_synthetic_entry(monkeypatch)))
        pinned = srv.last_payload
        assert "think" not in pinned
        assert pinned["options"]["num_ctx"] == 32768
        assert pinned["options"]["temperature"] == 0.7
        assert pinned["options"]["repeat_penalty"] == 1.05
        assert "num_predict" not in pinned["options"]
    finally:
        srv.shutdown()


def test_iter_ollama_chat_chunks_can_be_cancelled(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    stop = threading.Event()

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            return None

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            while not stop.is_set():
                try:
                    self.wfile.write(b" \n")
                    self.wfile.flush()
                except Exception:
                    return
                stop.wait(0.05)

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    _settings(monkeypatch, ollama_base_url=base, ollama_num_ctx="16384")

    async def _run():
        agen = oc.iter_ollama_chat_chunks(
            [{"role": "user", "content": "hi"}], "qwen2.5-coder:7b",
        )
        task = asyncio.create_task(agen.__anext__())
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await agen.aclose()

    try:
        asyncio.run(asyncio.wait_for(_run(), timeout=3))
    finally:
        stop.set()
        srv.shutdown()
