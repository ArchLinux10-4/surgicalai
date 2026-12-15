"""Sheet tool wiring: stop order, context kinds, Ask/Plan read-only gate."""
from __future__ import annotations

import pytest

from services import grok_agent_tools as gat
from services.pipeline.chat_stream import _ask_plan_execute_tool_round
from services.pipeline.file_requests import CONTEXT_TAG_KINDS
from tests.pipeline_source import pipeline_source


def _stop_tag_order(pipeline: str) -> list:
    """The agent stop-tag list as declared in the pipeline source (it is a
    function-local, so parse the literal instead of matching exact text)."""
    import ast
    import re
    m = re.search(r"_stop_tag_order = (\[[^\]]*\])", pipeline)
    assert m, "_stop_tag_order literal not found in pipeline source"
    return ast.literal_eval(m.group(1))


def test_stop_tag_order_includes_sheet():
    order = _stop_tag_order(pipeline_source())
    assert "sheet" in order
    # GPT only accepts the first four stop sequences; sheet must sit past them.
    assert order.index("sheet") >= 4


def test_context_tag_kinds_sheet():
    assert "sheet" in CONTEXT_TAG_KINDS


def test_grok_request_sheet_in_context_tools():
    assert gat.TOOL_REQUEST_SHEET in gat.CONTEXT_TOOLS


def test_ask_plan_sheet_write_blocked():
    from services.grok_ask_plan_native import _FakeMatch

    match = _FakeMatch('{"action":"transform","file":"a.xlsx","sql":"SELECT 1"}')
    parts = _ask_plan_execute_tool_round(
        sr_match=None,
        fr_match=None,
        gr_match=None,
        sheet_match=match,
        symbol_maps_by_name={},
        file_content_lookup={},
        user_id="u",
        session_id="s",
        tool_round=1,
    )
    assert parts
    assert "not available in this mode" in parts[0].lower()


def test_context_body_sheet_matches_tag_parser():
    payload = {"action": "inspect", "file": "budget.xlsx"}
    kind, body = gat._context_body(gat.TOOL_REQUEST_SHEET, payload)
    assert kind == "sheet"
    assert "inspect" in body
    from services.sheet_tools import parse_sheet_request

    parsed = parse_sheet_request(body)
    assert parsed.get("action") == "inspect"