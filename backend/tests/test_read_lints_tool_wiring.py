"""read_lints through parse_repo_request and execute_repo_tool."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services import repo_tools
from services.agent_tool_spec import code_tools_text, repo_text
from services.grok_agent_tools import _context_body, _schema_request_repo
from services.repo_tools import execute_repo_tool, parse_repo_request


def _parse(**body):
    return parse_repo_request(json.dumps(body))


def test_parse_keeps_paths_clamped_and_other_tools_unchanged():
    parsed = _parse(tool="read_lints", paths=["  a.py  ", "b.js", ""] + [f"x{i}.py" for i in range(12)])
    assert parsed["paths"] == ["a.py", "b.js"] + [f"x{i}.py" for i in range(8)]
    assert len(parsed["paths"]) == 10

    assert _parse(tool="git_status") == {"tool": "git_status", "path": "", "terms": [], "pattern": ""}
    assert "paths" not in _parse(tool="semantic_search", query="x")
    assert "read_lints" in repo_tools._TOOLS
    assert "Unknown repo tool" in _parse(tool="readlints")["_error"]


def test_parse_accepts_single_string_paths():
    assert _parse(tool="read_lints", paths="solo.py")["paths"] == ["solo.py"]


@pytest.fixture()
def folder(monkeypatch, tmp_path):
    (tmp_path / "a.py").write_text("x = missing()\n", encoding="utf-8")
    repo = {"id": "r1", "root_path": str(tmp_path), "user_id": "u1"}
    monkeypatch.setattr(repo_tools, "session_repo", lambda sid: repo)
    return repo


def test_execute_needs_paths_and_never_stages(folder, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("stage_path must not run for read_lints")

    monkeypatch.setattr(repo_tools, "stage_path", boom)
    out = execute_repo_tool("s1", "u1", _parse(tool="read_lints"))
    assert out.startswith("read_lints needs paths")
    out = execute_repo_tool("s1", "u1", _parse(tool="read_lints", paths=["a.py"]))
    assert "undefined name" in out.lower()
    assert "stage_path" not in out


def test_execute_falls_back_to_single_path(folder, monkeypatch):
    monkeypatch.setattr(repo_tools, "stage_path", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no stage")))
    out = execute_repo_tool("s1", "u1", {"tool": "read_lints", "path": "a.py", "terms": [], "pattern": ""})
    assert "undefined name" in out.lower()


def test_native_schema_and_context_body_forward_paths():
    enum = _schema_request_repo()["function"]["parameters"]["properties"]["tool"]["enum"]
    assert "read_lints" in enum
    props = _schema_request_repo()["function"]["parameters"]["properties"]
    assert "paths" in props
    assert props["paths"]["maxItems"] == 10
    kind, body = _context_body("request_repo", {
        "tool": "read_lints", "paths": ["src/a.py", "src/b.js"],
    })
    assert kind == "repo"
    assert json.loads(body) == {
        "tool": "read_lints", "path": "", "terms": [],
        "paths": ["src/a.py", "src/b.js"],
    }
    kind, plain = _context_body("request_repo", {"tool": "git_status"})
    assert json.loads(plain) == {"tool": "git_status", "path": "", "terms": []}


def test_repo_text_encourages_without_pressure_words():
    tag = repo_text("tag")
    function = repo_text("function")
    for text in (tag, function):
        assert "read_lints" in text
        for banned in ("MUST", "NEVER", "CRITICAL", "ALWAYS", "if in doubt"):
            assert banned not in text
        assert "waiting to be applied is not included" in text
    assert '<repo_request>{"tool":"read_lints","paths":["src/app.py"]}</repo_request>' in tag
    assert "read_lints (needs paths)" in function
    assert "<" not in function
    # Do not name tools that may be off.
    assert "run_process" not in tag and "run_process" not in function


def test_code_tools_repo_line_mentions_read_lints_only_when_repo_on():
    default = code_tools_text()
    assert "read_lints" not in default
    with_repo = code_tools_text(repo=True)
    assert "read_lints" in with_repo
    assert "After a substantive edit is applied" in with_repo
    tag = code_tools_text("tag", repo=True)
    function = code_tools_text("function", repo=True)
    assert tag.count("\n") == function.count("\n")
