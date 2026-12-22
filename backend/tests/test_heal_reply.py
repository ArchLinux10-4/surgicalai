from types import SimpleNamespace

import pytest

from services.heal_reply import classify_heal_reply, describe_reply, reply_text

BLOCK = '<surgical_edit>{"filename":"a","new_code":"x"}</surgical_edit>'


@pytest.mark.parametrize("text,stop,expected", [
    ("", "end_turn", "empty"),
    ("   \n", "", "empty"),
    (BLOCK, "end_turn", "edit_block"),
    (BLOCK + "\n" + BLOCK, "end_turn", "multiple_blocks"),
    ('<surgical_edit>{"filename":"a"', "max_tokens", "truncated"),
    ('<surgical_edit>{"filename":"a"', "end_turn", "malformed_block"),
    ("I need to see it first <search_request>foo</search_request>", "end_turn", "context_request"),
    ("No change is needed here; the code already handles it.", "end_turn", "decline"),
    ("Here is what I think about the design.", "end_turn", "prose_only"),
    ("Cannot comply with this edit.", "end_turn", "decline"),
])
def test_classes(text, stop, expected):
    assert classify_heal_reply(text, stop) == expected


def test_describe_reply_is_log_safe_and_complete():
    code = "```ts\n" + "x" * 5000 + "\n```"
    msg = SimpleNamespace(content=[SimpleNamespace(type="text", text="Sorry. " + code + " " + "tail" * 100)],
                          stop_reason="end_turn", usage=SimpleNamespace(input_tokens=10, output_tokens=20))
    d = describe_reply(msg, provider="claude", model="m")
    assert d["reply_class"] == "decline" or d["reply_class"] == "prose_only"
    assert d["output_tokens"] == 20 and d["stop_reason"] == "end_turn" and d["provider"] == "claude"
    assert "xxxxxxxxxx" not in d["head"] and len(d["head"]) < 500
    assert reply_text(SimpleNamespace(content=[SimpleNamespace(type="tool_use", text="no")])) == ""
