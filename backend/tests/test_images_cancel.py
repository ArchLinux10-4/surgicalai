"""Image Studio background jobs, cancel route, and polling."""
import asyncio
import json
import os
import sys
import threading
import types

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from routers import images  # noqa: E402
from routers.images import (  # noqa: E402
    ImageRequest,
    InputImage,
    _JOBS,
    _TOMBS,
    cancel_image,
    generate_image,
)


class _Resp:
    def __init__(self, status_code, text="", data=None):
        self.status_code = status_code
        self.text = text if text else (json.dumps(data) if data is not None else "")
        self._data = data

    def json(self):
        return self._data


@pytest.fixture(autouse=True)
def _cancel_test_env(monkeypatch):
    monkeypatch.setattr(images, "_flag", lambda name: False)
    monkeypatch.setattr(images, "_flag_default_on", lambda name: True)
    monkeypatch.setattr(images, "_resolve_openai_key", lambda uid: "sk-test")
    monkeypatch.setattr(images.time, "sleep", lambda s: None)
    monkeypatch.setattr(images, "POLL_INTERVAL_S", 0)
    _JOBS.clear()
    _TOMBS.clear()
    yield
    _JOBS.clear()
    _TOMBS.clear()


def _completed_body(rid="resp_ok"):
    return {
        "id": rid,
        "status": "completed",
        "output": [{
            "type": "image_generation_call",
            "status": "completed",
            "result": "aGVsbG8=",
            "output_format": "png",
        }],
    }


def test_create_payload_has_background_when_flag_on(monkeypatch):
    captured = []

    def post(url, json=None, headers=None, timeout=None):
        captured.append(json)
        return _Resp(200, data=_completed_body())

    monkeypatch.setattr(images.httpx, "post", post)
    monkeypatch.setattr(images.httpx, "get", lambda *a, **k: _Resp(200, data=_completed_body()))

    req = types.SimpleNamespace(state=types.SimpleNamespace(user_id="u1", is_admin=False))
    generate_image(ImageRequest(prompt="x"), req)
    assert captured[0].get("background") is True


def test_flag_off_omits_background(monkeypatch):
    monkeypatch.setattr(images, "_flag_default_on", lambda name: False)
    captured = []

    def post(url, json=None, headers=None, timeout=None):
        captured.append(json)
        return _Resp(200, data=_completed_body())

    monkeypatch.setattr(images.httpx, "post", post)
    req = types.SimpleNamespace(state=types.SimpleNamespace(user_id="u1", is_admin=False))
    generate_image(ImageRequest(prompt="x"), req)
    assert "background" not in captured[0]


def test_poll_then_complete(monkeypatch):
    posts = []
    gets = []

    def post(url, json=None, headers=None, timeout=None):
        posts.append(1)
        return _Resp(200, data={"id": "resp_p", "status": "queued", "output": []})

    def get(url, headers=None, timeout=None):
        gets.append(1)
        if len(gets) == 1:
            return _Resp(200, data={"id": "resp_p", "status": "in_progress", "output": []})
        return _Resp(200, data=_completed_body("resp_p"))

    monkeypatch.setattr(images.httpx, "post", post)
    monkeypatch.setattr(images.httpx, "get", get)

    req = types.SimpleNamespace(state=types.SimpleNamespace(user_id="u1", is_admin=False))
    out = generate_image(ImageRequest(prompt="x"), req)
    assert out["ok"] is True
    assert len(gets) >= 2


def test_cancel_mid_poll(monkeypatch):
    cancels = []
    job = images._Job(threading.Event())
    job.response_id = "resp_c"
    job.cancel.set()

    def post(url, json=None, headers=None, timeout=None):
        if url.endswith("/cancel"):
            cancels.append(1)
            return _Resp(200, data={"id": "resp_c", "status": "cancelled"})
        return _Resp(200)

    monkeypatch.setattr(images.httpx, "post", post)
    out = images._poll_background_job(
        {"id": "resp_c", "status": "queued", "output": []},
        "sk",
        job,
        {"model": "gpt-image-2"},
        [],
        "gpt-image-2",
    )
    assert out["error_code"] == "cancelled"
    assert cancels


def test_tombstone_cancel_before_register(monkeypatch):
    monkeypatch.setattr(images.httpx, "post", lambda *a, **k: _Resp(200, data=_completed_body()))
    monkeypatch.setattr(images.httpx, "get", lambda *a, **k: _Resp(200, data=_completed_body()))

    rid = "req-tombstone-01"
    req_state = types.SimpleNamespace(state=types.SimpleNamespace(user_id="u1", is_admin=False))

    async def do_cancel():
        return await cancel_image(images.CancelRequest(request_id=rid), req_state)

    asyncio.run(do_cancel())

    cancels = []

    def post(url, json=None, headers=None, timeout=None):
        if url.endswith("/cancel"):
            cancels.append(1)
            return _Resp(200, data={"id": "resp_t", "status": "cancelled"})
        return _Resp(200, data={"id": "resp_t", "status": "queued", "output": []})

    monkeypatch.setattr(images.httpx, "post", post)
    monkeypatch.setattr(images.httpx, "get", lambda *a, **k: _Resp(200, data={"id": "resp_t", "status": "in_progress", "output": []}))

    out = generate_image(ImageRequest(prompt="x", request_id=rid), req_state)
    assert out.get("error_code") == "cancelled" or cancels


def test_background_fallback(monkeypatch):
    posts = []

    def post(url, json=None, headers=None, timeout=None):
        posts.append(dict(json) if json else None)
        if len(posts) == 1:
            return _Resp(400, text='{"error":{"message":"background not supported","param":"background"}}')
        return _Resp(200, data=_completed_body())

    monkeypatch.setattr(images.httpx, "post", post)
    req = types.SimpleNamespace(state=types.SimpleNamespace(user_id="u1", is_admin=False))
    out = generate_image(ImageRequest(prompt="x"), req)
    assert out["ok"] is True
    assert out.get("cancellable") is False
    assert "background" not in (posts[1] or {})


def test_map_api_error_skips_top_level_background_param():
    body = json.dumps({"error": {"message": "bad", "param": "background", "code": "x"}})
    out = images._map_api_error(400, body)
    assert out["error_code"] != "param_unsupported"


def test_cancel_route_other_user(monkeypatch):
    images._register_job("u1", "req-other-user-x1")

    async def run():
        req = types.SimpleNamespace(state=types.SimpleNamespace(user_id="u2", is_admin=False))
        return await cancel_image(images.CancelRequest(request_id="req-other-user-x1"), req)

    r = asyncio.run(run())
    assert r["found"] is False