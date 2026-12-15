"""POST /api/voice/transcribe — key gate, validation, OpenAI call."""
from __future__ import annotations

import os
import sys

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from openai import NotFoundError

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


@pytest.fixture()
def voice_env(monkeypatch, tmp_path):
    import database as db
    from crypto_utils import encrypt_api_key
    from database import init_db, set_user_api_key

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "voice.db")
    init_db()

    from routers import voice as voice_router

    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        request.state.user_id = request.headers.get("X-Test-User", "")
        return await call_next(request)

    app.include_router(voice_router.router, prefix="/api/voice")
    client = TestClient(app)

    uid = "user-voice"
    set_user_api_key(uid, "openai", encrypt_api_key("sk-test"))

    class _FakeTranscriptions:
        def __init__(self):
            self.calls = 0
            self.models: list[str] = []

        def create(self, **kwargs):
            self.calls += 1
            model = kwargs.get("model")
            self.models.append(model)
            if model == "gpt-transcribe":
                req = httpx.Request(
                    "POST", "https://api.openai.com/v1/audio/transcriptions"
                )
                resp = httpx.Response(404, request=req)
                raise NotFoundError("model not found", response=resp, body=None)
            if model == "raise":
                raise RuntimeError("upstream boom")
            return type("R", (), {"text": " hello "})()

    fake_client = type(
        "C",
        (),
        {"audio": type("A", (), {"transcriptions": _FakeTranscriptions()})()},
    )()

    monkeypatch.setattr(voice_router, "_client_for", lambda _k: fake_client)

    return {
        "client": client,
        "uid": uid,
        "voice": voice_router,
        "fake": fake_client,
    }


def test_no_key_returns_400(monkeypatch, tmp_path):
    import database as db
    from database import init_db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "voice2.db")
    init_db()

    from routers import voice as voice_router

    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        request.state.user_id = "nobody"
        return await call_next(request)

    app.include_router(voice_router.router, prefix="/api/voice")
    client = TestClient(app)
    r = client.post(
        "/api/voice/transcribe",
        files={"file": ("v.webm", b"x" * 2000, "audio/webm")},
        headers={"X-Test-User": "nobody"},
    )
    assert r.status_code == 400
    assert "Settings" in r.json()["detail"]


def test_happy_path_fallback_model(voice_env):
    """First model not found -> whisper-1 succeeds."""
    client = voice_env["client"]
    r = client.post(
        "/api/voice/transcribe",
        files={"file": ("v.webm", b"x" * 2000, "audio/webm;codecs=opus")},
        headers={"X-Test-User": voice_env["uid"]},
    )
    assert r.status_code == 200
    assert r.json() == {"text": "hello"}
    models = voice_env["fake"].audio.transcriptions.models
    assert models == ["gpt-transcribe", "whisper-1"]


def test_tiny_payload_400(voice_env):
    client = voice_env["client"]
    r = client.post(
        "/api/voice/transcribe",
        files={"file": ("v.webm", b"tiny", "audio/webm")},
        headers={"X-Test-User": voice_env["uid"]},
    )
    assert r.status_code == 400
    assert "recorded" in r.json()["detail"].lower()
    assert voice_env["fake"].audio.transcriptions.calls == 0


def test_unsupported_type(voice_env):
    client = voice_env["client"]
    r = client.post(
        "/api/voice/transcribe",
        files={"file": ("t.txt", b"x" * 2000, "text/plain")},
        headers={"X-Test-User": voice_env["uid"]},
    )
    assert r.status_code == 415


def test_oversize(voice_env, monkeypatch):
    monkeypatch.setattr(voice_env["voice"], "MAX_AUDIO_BYTES", 500)
    client = voice_env["client"]
    r = client.post(
        "/api/voice/transcribe",
        files={"file": ("v.webm", b"x" * 2000, "audio/webm")},
        headers={"X-Test-User": voice_env["uid"]},
    )
    assert r.status_code == 413


def test_upstream_error_502_no_key_leak(voice_env, monkeypatch):
    def _boom(_k):
        class T:
            def create(self, **kwargs):
                raise RuntimeError("sk-test leaked")

        return type("C", (), {"audio": type("A", (), {"transcriptions": T()})()})()

    monkeypatch.setattr(voice_env["voice"], "_client_for", _boom)
    client = voice_env["client"]
    r = client.post(
        "/api/voice/transcribe",
        files={"file": ("v.webm", b"x" * 2000, "audio/webm")},
        headers={"X-Test-User": voice_env["uid"]},
    )
    assert r.status_code == 502
    body = r.text
    assert "sk-test" not in body

# ── Billed transcription calls are recorded against the user ───────────────
@pytest.fixture()
def recorded(monkeypatch):
    from services import usage_meter

    calls = []
    monkeypatch.setattr(
        usage_meter, "record_manual",
        lambda provider, model, **kw: calls.append({"provider": provider, "model": model, **kw}),
    )
    return calls


def test_transcription_is_recorded_for_the_user(voice_env, recorded):
    r = voice_env["client"].post(
        "/api/voice/transcribe",
        files={"file": ("v.webm", b"x" * 2000, "audio/webm")},
        headers={"X-Test-User": voice_env["uid"]},
    )
    assert r.status_code == 200
    assert len(recorded) == 1  # only the call that succeeded (whisper-1); the 404 is not billed
    event = recorded[0]
    assert (event["provider"], event["model"], event["purpose"]) == ("openai", "whisper-1", "voice")
    assert event["ctx"].user_id == voice_env["uid"]
    assert event["unattributed"] is False
    # whisper bills by duration and reports no tokens: visible, but flagged as an estimate
    assert event["estimated"] is True
    assert event["input_tokens"] == 0 and event["output_tokens"] == 0


def test_token_usage_from_the_response_is_recorded(voice_env, recorded):
    result = type("R", (), {
        "text": "hi",
        "usage": type("U", (), {"input_tokens": 120, "output_tokens": 9})(),
    })()
    voice_env["voice"]._record_voice_usage("u1", "gpt-transcribe", result)
    assert recorded[0]["input_tokens"] == 120
    assert recorded[0]["output_tokens"] == 9
    assert recorded[0]["estimated"] is False


def test_dict_usage_is_read_too(voice_env, recorded):
    result = type("R", (), {"usage": {"input_tokens": 5, "output_tokens": 2}})()
    voice_env["voice"]._record_voice_usage("u1", "gpt-transcribe", result)
    assert (recorded[0]["input_tokens"], recorded[0]["output_tokens"]) == (5, 2)


def test_failed_transcription_records_nothing(voice_env, recorded, monkeypatch):
    monkeypatch.setattr(voice_env["voice"], "TRANSCRIBE_MODELS", ("raise",))
    r = voice_env["client"].post(
        "/api/voice/transcribe",
        files={"file": ("v.webm", b"x" * 2000, "audio/webm")},
        headers={"X-Test-User": voice_env["uid"]},
    )
    assert r.status_code == 502
    assert recorded == []


def test_usage_recording_failure_never_breaks_voice_input(voice_env, monkeypatch):
    from services import usage_meter

    def _boom(*_a, **_k):
        raise RuntimeError("meter down")

    monkeypatch.setattr(usage_meter, "record_manual", _boom)
    r = voice_env["client"].post(
        "/api/voice/transcribe",
        files={"file": ("v.webm", b"x" * 2000, "audio/webm")},
        headers={"X-Test-User": voice_env["uid"]},
    )
    assert r.status_code == 200
    assert r.json() == {"text": "hello"}
