"""Dangling Ask/Plan tool markup.

The fixture is the first 368 characters of the Claude reply stored for
session bd0feddf-ed7c-4d3f-b8f0-671c686adc6e (message b818a241, 2026-12-12).
"""
import json
import re

from services.pipeline.chat_stream import _ask_plan_strip_tool_tags
from services.tool_markup import (
    TOOL_TAG_NAMES,
    close_dangling_tags,
    has_malformed_tool_markup,
    strip_dangling_markup,
)

BROKEN_FIRST_REPLY = (
    "I've confirmed QA reads its own `qa_model` setting, not the picker. "
    "Before finalizing, I'm checking whether any code, including QA, hardcodes "
    "the four Claude IDs being removed.\n\n"
    '<repo_request>{"tool":"search_repo","regex":"claude-(sonnet-4-5|opus-4-1|opus-4-5|haiku-4-5)",'
    '"glob":["backend/**/*.py","frontend/src/**/*.ts","frontend/src/**/*.tsx"]}</parameter>\n</invoke>'
)

LEAD_IN = (
    "I've confirmed QA reads its own `qa_model` setting, not the picker. "
    "Before finalizing, I'm checking whether any code, including QA, hardcodes "
    "the four Claude IDs being removed."
)


def test_fixture_is_the_stored_368():
    assert len(BROKEN_FIRST_REPLY) == 368


def test_close_repairs_the_incident():
    result, count = close_dangling_tags(BROKEN_FIRST_REPLY)
    assert count == 1
    match = re.search(r"<repo_request>\s*(.*?)\s*</repo_request>", result, re.DOTALL)
    assert match
    assert json.loads(match.group(1))["tool"] == "search_repo"
    assert "</parameter>" not in result
    assert "</invoke>" not in result
    assert result.startswith(LEAD_IN)


def test_close_leaves_a_correct_call_untouched():
    text = '<repo_request>{"tool":"git_status"}</repo_request>'
    result, count = close_dangling_tags(text)
    assert count == 0
    assert result is text


def test_close_does_not_repair_a_truncated_call():
    text = '<repo_request>{"tool":"search_repo","reg'
    result, count = close_dangling_tags(text)
    assert count == 0
    assert result is text


def test_strip_removes_the_incident_tag():
    assert strip_dangling_markup(BROKEN_FIRST_REPLY) == LEAD_IN


def test_strip_leaves_code_mentions_alone():
    inline = "Use `<repo_request>` to search"
    assert strip_dangling_markup(inline) is inline
    fenced = "See\n```\n<repo_request>{\"tool\":\"git_status\"}\n```\n"
    assert strip_dangling_markup(fenced) is fenced


def test_strip_removes_a_truncated_call_up_to_the_blank_line():
    text = 'Before.\n\n<repo_request>{"tool":"search_repo","reg\n\nAfter.'
    assert strip_dangling_markup(text) == "Before.\n\nAfter."


def test_has_malformed_tool_markup():
    assert has_malformed_tool_markup(BROKEN_FIRST_REPLY)
    assert has_malformed_tool_markup('<repo_request>{"tool":"search_repo","reg')
    assert not has_malformed_tool_markup("plain prose about the plan")
    assert not has_malformed_tool_markup("Use `<repo_request>` to search")
    assert not has_malformed_tool_markup('<repo_request>{"tool":"git_status"}</repo_request>')
    assert not has_malformed_tool_markup(
        'Example:\n```\n<repo_request>{"tool":"git_status"}\n```\n'
    )


def test_tag_names_match_the_stripper():
    for name in TOOL_TAG_NAMES:
        assert _ask_plan_strip_tool_tags(f"<{name}>x</{name}>") == ""
