import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services.usage_context import get_usage_context, set_usage_context, usage_purpose


def test_usage_purpose_restores_without_token():
    set_usage_context("s1", "u1", purpose="chat", turn_id="t1")
    with usage_purpose("qa"):
        assert get_usage_context().purpose == "qa"
    assert get_usage_context().purpose == "chat"