"""process_cli tag: a closed or truncated tag must become a tool call for Claude and GPT."""
import pytest

from services.aws_cli import context_tag_looks_real
from services.pipeline.file_requests import (
    CLAUDE_CONTEXT_TAG_KINDS,
    CONTEXT_TAG_KINDS,
    recover_stopped_context_tag,
)


def test_process_is_a_context_kind_for_every_model():
    assert "process" in CONTEXT_TAG_KINDS
    assert "process" in CLAUDE_CONTEXT_TAG_KINDS


@pytest.mark.parametrize("body", [
    "start npm run dev", "list", "read 2\nwait: 5", "stop 1", "input 1 y",
    "st", "s", "  list", "Start npm test",
])
def test_real_process_bodies_are_accepted(body):
    assert context_tag_looks_real("process", body) is True


@pytest.mark.parametrize("body", [
    "I will start the server", "the process_cli tag", "Run it", "x", "start-ish stuff here",
])
def test_prose_is_rejected(body):
    assert context_tag_looks_real("process", body) is False


def test_empty_body_is_not_rejected_yet():
    assert context_tag_looks_real("process", "") is True


def test_other_tags_are_unchanged():
    assert context_tag_looks_real("aws", "aws s3 ls") is True
    assert context_tag_looks_real("local", "action: exec") is True
    assert context_tag_looks_real("git", "git status") is True
    assert context_tag_looks_real("search", '{"terms":["a"]}') is True
    assert context_tag_looks_real("search", "start x") is False


def test_truncated_tag_is_recovered_as_a_process_call():
    body = "start npm run dev"
    full = "Starting the dev server.\n\n<process_cli>" + body
    tag_defs = {"process": {"open": "<process_cli>", "close": "</process_cli>"}}

    def capture(kind, block):
        return (kind, (block or "").strip())

    assert recover_stopped_context_tag("in_process", full, body, tag_defs, capture) == ("process", body)