"""Image Studio tool options, errors, and safety_identifier retry."""
import json
import os
import re
import sys
import types
from pathlib import Path

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from routers import images  # noqa: E402


@pytest.fixture(autouse=True)
def _blocking_image_mode(monkeypatch):
    """Existing tests mock a single finished POST; disable background polling."""
    monkeypatch.setattr(images, "_flag_default_on", lambda name: False)
from routers.images import (  # noqa: E402
    IMAGE_TOOL_MODEL,
    IMAGE_TOOL_MODELS,
    ImageRequest,
    InputImage,
    _build_payload,
    _build_tool,
    _extract_result,
    _map_api_error,
    _validate,
    generate_image,
)


def test_default_tool_is_gpt_image_2_only():
    tool = _build_payload(ImageRequest(prompt="x"))["tools"][0]
    assert tool == {"type": "image_generation", "model": "gpt-image-2"}


def test_xhigh_on_gpt_image_2_coerces_to_high():
    tool, notes = _build_tool(ImageRequest(prompt="x", quality="xhigh"))
    assert tool["quality"] == "high"
    assert any("2.5" in n for n in notes)


def test_xhigh_on_26_flare_kept():
    tool, _ = _build_tool(ImageRequest(prompt="x", image_model="gpt-image-2.6-flare", quality="xhigh"))
    assert tool["quality"] == "xhigh"
    assert tool["model"] == "gpt-image-2.6-flare"


def test_unknown_image_model_falls_back():
    tool, _ = _build_tool(ImageRequest(prompt="x", image_model="gpt-image-9"))
    assert tool["model"] == IMAGE_TOOL_MODEL


def test_transparent_jpeg_forces_png():
    tool, notes = _build_tool(
        ImageRequest(prompt="x", background="transparent", output_format="jpeg"),
    )
    assert tool["output_format"] == "png"
    assert tool["background"] == "transparent"
    assert any("PNG" in n for n in notes)


def test_compression_only_for_jpeg_webp():
    tool, _ = _build_tool(
        ImageRequest(prompt="x", output_format="webp", output_compression=40),
    )
    assert tool["output_compression"] == 40
    tool_png, _ = _build_tool(
        ImageRequest(prompt="x", output_format="png", output_compression=40),
    )
    assert "output_compression" not in tool_png
    tool_full, _ = _build_tool(
        ImageRequest(prompt="x", output_format="jpeg", output_compression=100),
    )
    assert "output_compression" not in tool_full


def test_complexity_only_on_26():
    tool, notes = _build_tool(
        ImageRequest(prompt="x", image_model="gpt-image-2", complexity="low"),
    )
    assert "complexity" not in tool
    assert any("2.6" in n for n in notes)
    tool26, _ = _build_tool(
        ImageRequest(prompt="x", image_model="gpt-image-2.6-flare", complexity="low"),
    )
    assert tool26["complexity"] == "low"


def test_moderation_low_only():
    tool, _ = _build_tool(ImageRequest(prompt="x", moderation="low"))
    assert tool["moderation"] == "low"
    tool_auto, _ = _build_tool(ImageRequest(prompt="x", moderation="auto"))
    assert "moderation" not in tool_auto


def test_action_auto_omitted_edit_sent():
    tool, _ = _build_tool(ImageRequest(prompt="x", action="generate"))
    assert tool["action"] == "generate"
    tool_auto, _ = _build_tool(ImageRequest(prompt="x", action="auto"))
    assert "action" not in tool_auto


def test_validate_action_edit_needs_context():
    err = _validate(ImageRequest(prompt="x", action="edit"))
    assert err and err["error_code"] == "action_needs_image"
    assert _validate(
        ImageRequest(
            prompt="x",
            action="edit",
            images=[InputImage(base64="aGVsbG8=", mime="image/png")],
        ),
    ) is None
    assert _validate(
        ImageRequest(prompt="x", action="edit", previous_response_id="resp_abc"),
    ) is None


def test_extract_result_applied_and_revised_prompt():
    data = {
        "id": "resp_1",
        "output": [{
            "type": "image_generation_call",
            "status": "completed",
            "result": "aGVsbG8=",
            "output_format": "png",
            "size": "1024x1024",
            "revised_prompt": "A cat",
        }],
    }
    tool = {"model": "gpt-image-2", "size": "2048x2048"}
    out = _extract_result(data, tool, ["note"])
    assert out["ok"] is True
    assert out["applied"]["revised_prompt"] == "A cat"
    assert out["applied"]["size"] == "1024x1024"
    assert out["notes"] == ["note"]


def test_extract_result_call_error():
    err_body = {"error": {"code": "moderation_blocked", "message": "blocked", "type": "x"}}
    data = {
        "output": [{
            "type": "image_generation_call",
            "status": "failed",
            "error": err_body["error"],
        }],
    }
    out = _extract_result(data, {"model": "gpt-image-2"}, [])
    assert out["ok"] is False
    assert out["error_code"] == "moderation_blocked"


def test_map_api_error_param_before_legacy_safety():
    body = json.dumps({
        "error": {
            "message": "Unknown parameter: 'safety_identifier'.",
            "param": "safety_identifier",
            "code": "unknown_parameter",
            "type": "invalid_request_error",
        },
    })
    out = _map_api_error(400, body)
    assert out["error_code"] == "param_unsupported"
    assert "safety_identifier" in out["detail"]


def test_map_api_error_moderation_blocked_with_details():
    body = json.dumps({
        "error": {
            "code": "moderation_blocked",
            "message": "blocked",
            "moderation_details": {
                "moderation_stage": "input",
                "categories": ["violence"],
            },
        },
    })
    out = _map_api_error(400, body)
    assert out["error_code"] == "moderation_blocked"
    assert "input" in out["detail"]


def test_map_api_error_image_model_unavailable():
    out = _map_api_error(404, "model gpt-image-2.6-flare not found", "gpt-image-2.6-flare")
    assert out["error_code"] == "image_model_unavailable"


def test_map_api_error_verified_still_first():
    out = _map_api_error(403, "organization must be verified", None)
    assert out["error_code"] == "org_not_verified"


def test_generate_image_retries_without_safety_identifier(monkeypatch):
    posts = []

    class _Resp:
        def __init__(self, status_code, text, data=None):
            self.status_code = status_code
            self.text = text
            self._data = data

        def json(self):
            return self._data

    def fake_post(url, json=None, headers=None, timeout=None):
        posts.append(dict(json) if json else None)
        if len(posts) == 1:
            return _Resp(400, '{"error":{"message":"bad safety_identifier"}}')
        return _Resp(200, "ok", {
            "id": "resp_ok",
            "output": [{
                "type": "image_generation_call",
                "status": "completed",
                "result": "aGVsbG8=",
                "output_format": "png",
            }],
        })

    monkeypatch.setattr(images, "_resolve_openai_key", lambda uid: "sk-test")
    monkeypatch.setattr(images.httpx, "post", fake_post)
    monkeypatch.setattr(images, "_flag", lambda name: False)

    req = types.SimpleNamespace(state=types.SimpleNamespace(user_id="u1", is_admin=False))
    out = generate_image(ImageRequest(prompt="hello"), req)
    assert out["ok"] is True
    assert "applied" in out
    assert len(posts) == 2
    assert "safety_identifier" in posts[0]
    assert "safety_identifier" not in posts[1]


def test_file_ids_flag_off_uses_image_url(monkeypatch):
    monkeypatch.setattr(images, "_flag", lambda name: False)
    body = ImageRequest(
        prompt="x",
        images=[InputImage(base64="aGVsbG8=", mime="image/png")],
    )
    payload = _build_payload(body)
    content = payload["input"][0]["content"]
    assert any("image_url" in c for c in content if c.get("type") == "input_image")


def test_file_ids_flag_on_uses_file_id(monkeypatch):
    monkeypatch.setattr(images, "_flag", lambda name: name == "image_studio_use_file_ids")
    body = ImageRequest(
        prompt="x",
        images=[InputImage(base64="aGVsbG8=", mime="image/png")],
    )
    payload = _build_payload(body, file_ids=["file-abc"])
    content = payload["input"][0]["content"]
    assert content[1] == {"type": "input_image", "file_id": "file-abc"}


def test_upload_failure_falls_back(monkeypatch):
    monkeypatch.setattr(images, "_flag", lambda name: name == "image_studio_use_file_ids")
    monkeypatch.setattr(images, "_upload_input_files", lambda imgs, key: None)
    monkeypatch.setattr(images, "_post_responses", lambda p, k: types.SimpleNamespace(
        status_code=200,
        text="{}",
        json=lambda: {
            "id": "r",
            "output": [{
                "type": "image_generation_call",
                "status": "completed",
                "result": "x",
                "output_format": "png",
            }],
        },
    ))
    req = types.SimpleNamespace(state=types.SimpleNamespace(user_id="u1", is_admin=False))
    monkeypatch.setattr(images, "_resolve_openai_key", lambda uid: "sk")
    out = generate_image(
        ImageRequest(prompt="p", images=[InputImage(base64="aGVsbG8=", mime="image/png")]),
        req,
    )
    assert out["ok"] is True


def test_frontend_model_ids_match_backend():
    cap_path = Path(_BACKEND).parent / "frontend/src/lib/imageCapabilities.ts"
    text = cap_path.read_text(encoding="utf-8")
    ids = set(re.findall(r"id: '([^']+)'", text))
    assert ids == set(IMAGE_TOOL_MODELS.keys())