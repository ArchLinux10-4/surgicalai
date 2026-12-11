"""semantic_search through parse_repo_request and execute_repo_tool."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services import repo_tools
from services import semantic_index as sx
from services.repo_tools import execute_repo_tool, parse_repo_request


def _parse(**body):
    return parse_repo_request(json.dumps(body))


def test_parse_keeps_query_and_clamps_limit_and_truncates_query():
    parsed = _parse(tool="semantic_search", query="  retry failed payments  ", limit=999)
    assert parsed["query"] == "retry failed payments" and parsed["limit"] == 30
    assert _parse(tool="semantic_search", query="q" * 900)["query"] == "q" * 500
    assert _parse(tool="semantic_search", query="x", limit=7)["limit"] == 7


def test_other_tools_keep_their_exact_parsed_shape():
    assert _parse(tool="git_status") == {"tool": "git_status", "path": "", "terms": [], "pattern": ""}
    assert "query" not in _parse(tool="semantic_search", query="   ")
    assert "limit" not in _parse(tool="semantic_search", query="x", limit="many")
    assert "semantic_search" in repo_tools._TOOLS
    assert "Unknown repo tool" in _parse(tool="semantic_searh")["_error"]


@pytest.fixture()
def folder(monkeypatch, tmp_path):
    repo = {"id": "r1", "root_path": str(tmp_path), "user_id": "u1"}
    monkeypatch.setattr(repo_tools, "session_repo", lambda sid: repo)
    return repo


def test_execute_with_the_feature_off_says_so_and_never_embeds(folder, monkeypatch):
    monkeypatch.setattr(sx, "enabled", lambda: False)
    monkeypatch.setattr(sx, "_embed_call", lambda *a, **k: pytest.fail("must not embed while off"))
    out = execute_repo_tool("s1", "u1", _parse(tool="semantic_search", query="where do we retry"))
    assert out.startswith("Semantic search is turned off.")


def test_execute_passes_query_path_and_limit_through(folder, monkeypatch):
    seen = {}

    def fake(repo, query, prefix="", limit=10):
        seen.update(repo=repo["id"], query=query, prefix=prefix, limit=limit)
        return "hit"

    monkeypatch.setattr(sx, "search", fake)
    out = execute_repo_tool("s1", "u1", _parse(tool="semantic_search", query="retry", path="src", limit=4))
    assert out == "hit"
    assert seen == {"repo": "r1", "query": "retry", "prefix": "src", "limit": 4}
    execute_repo_tool("s1", "u1", _parse(tool="semantic_search", query="retry"))
    assert seen["limit"] == 10


def test_execute_without_a_query_explains_how_to_ask(folder, monkeypatch):
    monkeypatch.setattr(sx, "enabled", lambda: True)
    out = execute_repo_tool("s1", "u1", {"tool": "semantic_search"})
    assert out.startswith("semantic_search needs a query")


def test_a_failure_inside_search_is_text_not_an_exception(folder, monkeypatch):
    monkeypatch.setattr(sx, "search", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    out = execute_repo_tool("s1", "u1", _parse(tool="semantic_search", query="q"))
    assert out.startswith("Repo tool failed")


def test_no_open_folder_is_still_reported(monkeypatch):
    monkeypatch.setattr(repo_tools, "session_repo", lambda sid: None)
    out = execute_repo_tool("s1", "u1", _parse(tool="semantic_search", query="q"))
    assert out == "This chat has no open folder."
