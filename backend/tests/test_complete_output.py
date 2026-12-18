"""Command output is complete or refused. No partial text."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from services.cli_output import quote_rejection, unquoted_metachar
from services.limits import ASK_PLAN_MAX_CALLS, LOCAL_OUTPUT_MAX_CHARS
from services.local_exec import format_local_result, parse_local_body


def test_unquoted_pipe_is_named_and_quoted_pipe_is_allowed():
    assert unquoted_metachar("pgrep -lf 'a|b'") is None
    assert unquoted_metachar("ls | wc") == "|"
    assert unquoted_metachar('echo "$(id)"') == "$"
    assert "no limit" in quote_rejection("|")


def test_local_parser_accepts_quoted_pipe():
    parsed = parse_local_body("action: exec\npgrep -lf 'a|b'")
    assert parsed.get("error") is None
    assert "a|b" in parsed["command"]
    rejected = parse_local_body("action: exec\nls | wc")
    assert "Unquoted" in rejected["error"]


def test_complete_listing_is_shown_whole():
    text = "x" * 32039
    out = format_local_result({"exit_code": 0, "stdout": text, "stderr": ""})
    assert "complete" in out
    assert text in out


def test_over_cap_shows_nothing_from_the_output():
    secret = "SECRET-ROW-" + ("z" * 20)
    text = secret + ("y" * LOCAL_OUTPUT_MAX_CHARS)
    out = format_local_result({"exit_code": 0, "stdout": text, "stderr": ""})
    assert "Output not shown" in out
    assert secret not in out
    assert "pgrep -lf" in out


def test_old_helper_cut_is_refused():
    out = format_local_result({
        "exit_code": 0,
        "stdout": "pid 1\n[output truncated at 32000 characters]",
        "stderr": "",
        "truncated": True,
    })
    assert "Output not shown" in out
    assert "pid 1" not in out


def test_timeout_is_labelled_incomplete():
    out = format_local_result({
        "exit_code": None, "stdout": "partial", "stderr": "", "timed_out": True,
    })
    assert "INCOMPLETE" in out
    assert "partial" in out


def test_offline_cap_is_tighter(monkeypatch):
    from services.limits import OFFLINE_OUTPUT_MAX_CHARS
    text = "q" * (OFFLINE_OUTPUT_MAX_CHARS + 1)
    out = format_local_result({"exit_code": 0, "stdout": text, "stderr": ""}, cap=OFFLINE_OUTPUT_MAX_CHARS)
    assert "Output not shown" in out
    assert "q" * 50 not in out


def test_read_names_the_range_and_list_refuses_a_partial_directory():
    read = format_local_result({
        "content": "a\nb\n", "lines_from": 1, "lines_to": 2, "lines_total": 10, "truncated": True,
    })
    assert "Lines 1-2 of 10" in read
    listing = format_local_result({
        "entries": [{"name": "a"}], "truncated": True, "total": 900,
    })
    assert "900 entries" in listing
    assert "none are shown" in listing


def test_git_and_aws_accept_quoted_metacharacters():
    from services.aws_cli import _reject_command
    from services.git_cli import _reject_syntax
    assert _reject_syntax("git log --grep='a|b'") is None
    assert _reject_syntax("git status && git diff")
    query = "--query 'a[?b==`x`] | [0]'"
    assert _reject_command(f"aws ec2 describe-instances {query}") is None
    assert _reject_command("aws s3 ls | head")


def test_helper_ceiling_returns_no_partial_stdout(tmp_path, monkeypatch):
    import local_agent_core as core
    monkeypatch.setattr(core, "HARD_CEILING", 1000)
    huge = core.run_exec([sys.executable, "-c", "print('x' * 5000)"], cwd=str(tmp_path), timeout_s=5)
    assert huge.get("status") == 413
    assert not huge.get("stdout")


def test_process_read_continues_in_order():
    from services.process_manager import READ_OUTPUT_CAP, _LiveProcess
    proc = _LiveProcess(
        db_id="1", session_id="s", master_fd=0, pid=1, pgid=1,
        lstart="", command="x",
    )
    blob = b"a" * (READ_OUTPUT_CAP + 50)
    proc.append(blob)
    first, nxt, cut = proc.read_raw(0)
    assert cut is True
    assert len(first) == READ_OUTPUT_CAP
    second, _nxt2, cut2 = proc.read_raw(nxt)
    assert cut2 is False
    assert first + second == blob


def test_followup_does_not_say_stop_and_dispatch_end_is_logged():
    from tests.pipeline_source import pipeline_source
    src = pipeline_source()
    follow = src[src.find("def _terminal_followup"): src.find("def _terminal_followup") + 700]
    assert "and stop" not in follow
    assert '_dispatch_end(bool(_git_done.get("ok")), _git_note' in src
    assert '_dispatch_end(True, _git_note)' not in src
    assert '_dispatch_end(_local_status in ("zero", "read", "write"),' in src
    for note in ("_aws_note", "_proc_note"):
        assert f"_dispatch_end(True, {note})" in src


def test_playbook_reaches_every_online_form():
    from services.agent_tool_spec import git_cli_text, local_text, process_text
    from services.aws_cli import aws_agent_guidance
    from services.grok_agent_tools import build_grok_system_suffix
    for text in (local_text("tag"), local_text("function")):
        assert "pgrep -lf" in text
        assert "never conclude" in text.lower() or "Never conclude" in text
        assert "120 seconds" in text
    assert "git diff --stat" in git_cli_text("function")
    assert "--max-items" in aws_agent_guidance()
    proc_tag = process_text("tag").lower()
    assert "more output is waiting" in proc_tag
    assert "long time" in proc_tag or "keep running" in proc_tag
    suffix = build_grok_system_suffix("edit", local_enabled=True, git_enabled=True, aws_enabled=True, process_enabled=True)
    assert "pgrep -lf" in suffix
    assert "git diff --stat" in suffix
    off = build_grok_system_suffix("edit")
    assert "pgrep -lf" not in off


def test_ask_plan_allows_eight_reads():
    assert ASK_PLAN_MAX_CALLS == 8
