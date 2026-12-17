"""Only the provider transports are simulated for the request-shape checks."""
import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

try:
    import httpx2 as claude_http
except ImportError:
    claude_http = httpx

import database
from middleware.rate_limiter import _RateLimiter
from routers import prompt_engineer as pe
from services.usage_context import get_usage_context

PATH = "/api/chat/prompt-engineer"
TEXT = "Expert: Python QA\nReview the Python PR against its base. Report only verified regressions."


def events(res):
    return [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")]


def sse(transport, *items):
    body = "".join(f"event: {item['type']}\ndata: {json.dumps(item)}\n\n" for item in items)
    return transport.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(pe.router, prefix="/api/chat")

    @app.middleware("http")
    async def identity(request, call_next):
        request.state.user_id = "user1"
        return await call_next(request)

    monkeypatch.setattr(pe, "get_setting", lambda name, default="": default)
    monkeypatch.setattr(pe, "require_session_access", lambda sid, uid: None)
    monkeypatch.setattr(database, "get_setting", lambda name, default="": default)
    monkeypatch.setattr(pe, "_resolve_key", lambda uid, p: "test-key" if uid == "user1" else "")
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_one_metered_call_using_real_sdk(client, monkeypatch, provider):
    calls = []
    sessions = []
    monkeypatch.setattr(pe, "require_session_access", lambda sid, uid: sessions.append((sid, uid)))
    draft = "QA this Python PR"

    def handler(req):
        data = json.loads(req.content)
        calls.append((data, get_usage_context()))
        assert "tools" not in data and data["stream"] is True
        if provider == "anthropic":
            assert data["messages"] == [{"role": "user", "content": draft}]
            assert data["max_tokens"] == 1536 and data["output_config"] == {"effort": "low"}
            assert data["model"] == "claude-fable-5-2"
            assert "## Frontend UX" not in data["system"]
            return sse(claude_http,
                {"type": "message_start", "message": {
                    "id": "m", "type": "message", "role": "assistant", "model": data["model"],
                    "content": [], "stop_reason": None, "usage": {"input_tokens": 11, "output_tokens": 1}}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": TEXT}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 7}},
                {"type": "message_stop"},
            )
        assert data["model"] == "gpt-6.3-astra" and data["input"] == draft
        assert data["store"] is False and data["max_output_tokens"] == 1536
        assert data["reasoning"] == {"effort": "low"}
        assert "## Frontend UX" not in data["instructions"]
        return sse(httpx,
            {"type": "response.reasoning_summary_text.delta", "delta": "not part of the draft"},
            {"type": "response.output_text.delta", "delta": TEXT, "item_id": "m", "output_index": 0, "content_index": 0},
            {"type": "response.completed", "response": {
                "id": "r", "object": "response", "model": data["model"], "status": "completed",
                "usage": {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18}}},
        )

    sdk, name, transport = ((pe.anthropic, "AsyncAnthropic", claude_http) if provider == "anthropic"
                            else (pe.openai, "AsyncOpenAI", httpx))
    original = getattr(sdk, name)

    def factory(**kwargs):
        assert kwargs == {"api_key": "test-key", "max_retries": 0, "timeout": 10.0}
        return original(**kwargs, http_client=transport.AsyncClient(transport=transport.MockTransport(handler)))

    monkeypatch.setattr(sdk, name, factory)
    res = client.post(PATH, json={"draft": draft, "provider": provider, "session_id": "s1"})
    assert res.status_code == 200, res.text
    assert events(res) == [{"delta": TEXT}, {"end": "complete"}]
    assert sessions == [("s1", "user1")]
    [(_, ctx)] = calls
    assert (ctx.purpose, ctx.user_id, ctx.session_id) == ("prompt_engineer", "user1", "s1")


@pytest.mark.parametrize("setting,value", [("ollama_enabled", "true"), ("architect_model", "ollama:qwen")])
def test_offline_blocks_even_with_cloud_keys(client, monkeypatch, setting, value):
    monkeypatch.setattr(pe, "get_setting", lambda k, d="": value if k == setting else d)
    monkeypatch.setattr(pe, "_resolve_key", lambda *_: pytest.fail("offline must not request a cloud key"))
    assert client.post(PATH, json={"session_id": "s1", "draft": "Hello", "provider": "openai"}).status_code == 403


def test_no_fallback_or_invalid_provider(client, monkeypatch):
    monkeypatch.setattr(pe, "_resolve_key", lambda uid, provider: "" if provider == "openai" else "other")
    monkeypatch.setattr(pe, "_generate", lambda *_: pytest.fail("must not contact a provider"))
    assert client.post(PATH, json={"session_id": "s1", "draft": "Hi", "provider": "openai"}).status_code == 403
    for bad in ({"provider": "grok"}, {"draft": "  "}, {"draft": "a" * 4001}, {"attachments": ["x"]}):
        assert client.post(PATH, json={"session_id": "s1", "draft": "Hi", "provider": "anthropic", **bad}).status_code == 422


def test_other_session_blocked_before_provider_call(client, monkeypatch):
    def deny(*args):
        raise HTTPException(403, "Not your session")
    monkeypatch.setattr(pe, "require_session_access", deny)
    monkeypatch.setattr(pe, "_generate", lambda *_: pytest.fail("unexpected call"))
    assert client.post(PATH, json={"draft": "Hi", "provider": "openai", "session_id": "other"}).status_code == 403


def test_ux_guide_only_when_enabled(client, monkeypatch):
    instructions = []

    async def generate(req, key, guide):
        assert get_usage_context().session_id == "s1"
        instructions.append(guide)
        yield "Expert: UX design\nImprove the sidebar hierarchy."
        yield None

    monkeypatch.setattr(pe, "_generate", generate)
    for setting in ("on", "off"):
        monkeypatch.setattr(database, "get_setting", lambda k, d: setting)
        assert client.post(PATH, json={"session_id": "s1", "draft": "Redesign the sidebar UI", "provider": "openai"}).is_success
    assert "Match the existing design system" in instructions[0]
    assert "Match the existing design system" not in instructions[1]


@pytest.mark.parametrize("prefix", ["", TEXT[:int(len(TEXT) * .89)]])
def test_timeout_preserves_partial_text_without_retry(client, monkeypatch, prefix):
    calls = []

    async def slow(*args):
        calls.append(1)
        if prefix:
            yield prefix[:7]
            yield prefix[7:]
        await asyncio.sleep(1)

    monkeypatch.setattr(pe, "DEADLINE", .02)
    monkeypatch.setattr(pe, "_generate", slow)
    payload = {"session_id": "s1", "draft": "Draft", "provider": "anthropic"}
    result = events(client.post(PATH, json=payload))
    assert result[-1] == {"end": "timeout"}
    assert "".join(e.get("delta", "") for e in result) == prefix
    assert len(calls) == 1


@pytest.mark.parametrize("broken", [False, True])
def test_unconfirmed_stream_never_promoted_to_complete(client, monkeypatch, broken):
    async def partial(*args):
        yield TEXT
        if broken:
            raise OSError("provider details must not leak")
    monkeypatch.setattr(pe, "_generate", partial)
    result = events(client.post(PATH, json={"session_id": "s1", "draft": "QA this PR", "provider": "openai"}))
    assert result == [{"delta": TEXT}, {"end": "interrupted"}]


def test_rewrite_limits_do_not_spend_send_quota():
    limiter = _RateLimiter()
    for _ in range(4):
        assert limiter.check("user", PATH).allowed
    assert not limiter.check("user", PATH).allowed
    assert limiter.check("other", PATH).allowed
    for _ in range(10):
        assert limiter.check("user", "/api/chat/smart-stream").allowed
