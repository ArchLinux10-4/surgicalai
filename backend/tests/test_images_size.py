"""Image Studio size validation and payload wiring."""
import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from routers.images import (  # noqa: E402
    ALLOWED_SIZES,
    IMAGE_TOOL_MODEL,
    ImageRequest,
    _build_payload,
    _size_allowed,
)


def test_size_allowed_presets_and_custom():
    for s in ALLOWED_SIZES:
        assert _size_allowed(s)
    assert _size_allowed("1280x1920")
    assert not _size_allowed("1000x1000")
    assert not _size_allowed("4000x2160")
    assert not _size_allowed("4096x1024")
    assert not _size_allowed("512x512")
    assert not _size_allowed("junk")


def test_build_payload_pins_image_tool_and_custom_size():
    body = ImageRequest(prompt="test", size="1280x1920")
    payload = _build_payload(body)
    tool = payload["tools"][0]
    assert tool["model"] == IMAGE_TOOL_MODEL
    assert tool["size"] == "1280x1920"


def test_build_payload_omits_auto_and_invalid_size():
    auto = _build_payload(ImageRequest(prompt="test", size="auto"))
    assert "size" not in auto["tools"][0]

    bad = _build_payload(ImageRequest(prompt="test", size="1000x1000"))
    assert "size" not in bad["tools"][0]