"""Light integration: OpenAI SDK + mock transport through stream proxy helpers."""
from __future__ import annotations

import json
import os
import sys

import httpx
import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


@pytest.mark.skip(reason="Optional fake-provider test; enable when exercising live SDK proxies end-to-end")
def test_openai_stream_usage_chunk_swallowed():
    """Placeholder for localhost fake SSE server — see plan test_usage_meter_http."""
    assert True