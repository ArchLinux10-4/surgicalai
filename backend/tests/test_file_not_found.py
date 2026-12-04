"""Shared chat file lookup and not-found messages."""
from services.pipeline import file_not_found_message, resolve_chat_file


def test_resolve_exact_match():
    lookup = {"App.tsx": "code"}
    name, content, cands = resolve_chat_file("App.tsx", lookup)
    assert name == "App.tsx"
    assert content == "code"
    assert cands == []


def test_resolve_basename_before_substring():
    lookup = {
        "frontend/src/App.tsx": "a",
        "backend/App.tsx": "b",
    }
    name, content, cands = resolve_chat_file("App.tsx", lookup)
    assert content in ("a", "b")
    assert len(cands) >= 1


def test_resolve_substring_fallback():
    lookup = {"backend/routers/topPaidJobsRoutes.js": "router"}
    name, content, cands = resolve_chat_file("topPaidJobsRoutes.js", lookup)
    assert "router" == content
    assert "topPaidJobsRoutes" in name


def test_not_found_keeps_prefix_and_suggests_repo():
    msg = file_not_found_message("missing.py", ["main.py"], repo_open=True)
    assert "FILE NOT FOUND: 'missing.py'" in msg
    assert "Did you mean: main.py" in msg
    assert "find_files" in msg
    assert "read_repo_file" in msg


def test_not_found_without_repo():
    msg = file_not_found_message("x.py", [], repo_open=False)
    assert msg.startswith("FILE NOT FOUND: 'x.py'")
    assert "Only files already in this chat" in msg
    assert "find_files" not in msg