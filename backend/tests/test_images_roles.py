"""Image Studio role_hint prepended to prompt when images are sent."""
import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from routers.images import (  # noqa: E402
    ImageRequest,
    InputImage,
    _build_payload,
    _build_request,
    _validate,
)


def test_no_hint_unchanged_prompt():
    p = _build_payload(ImageRequest(prompt="hello"))
    text = p["input"][0]["content"][0]["text"]
    assert text == "hello"


def test_hint_prepended_with_images():
    imgs = [
        InputImage(base64="aGVsbG8=", mime="image/png"),
        InputImage(base64="d29ybGQ=", mime="image/png"),
    ]
    p = _build_payload(ImageRequest(
        prompt="make it blue",
        images=imgs,
        role_hint="Edit Image 1. Use Image 2 only as references; do not edit them.",
    ))
    text = p["input"][0]["content"][0]["text"]
    assert text.startswith("Edit Image 1.")
    assert text.endswith("make it blue")
    assert len(p["input"][0]["content"]) == 3


def test_hint_with_file_ids_order():
    imgs = [InputImage(base64="aGVsbG8=", mime="image/png")]
    p, _ = _build_request(
        ImageRequest(prompt="x", images=imgs, role_hint="Ref only."),
        file_ids=["file-abc"],
    )
    assert p["input"][0]["content"][0]["text"] == "Ref only.\n\nx"
    assert p["input"][0]["content"][1] == {"type": "input_image", "file_id": "file-abc"}


def test_hint_without_images_ignored():
    p = _build_payload(ImageRequest(prompt="x", role_hint="should not appear"))
    assert p["input"][0]["content"][0]["text"] == "x"


def test_validate_long_role_hint():
    err = _validate(ImageRequest(prompt="x", role_hint="x" * 501))
    assert err and err["error_code"] == "bad_role_hint"


def test_validate_role_hint_ok():
    assert _validate(ImageRequest(prompt="x", role_hint="short")) is None