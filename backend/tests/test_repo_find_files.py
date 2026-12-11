"""find_files repo tool and search_repo consistency."""
import json
import subprocess

import pytest

from services.repo_tools import _find_files, _search, execute_repo_tool, parse_repo_request


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_repo(path):
    path.mkdir()
    _git(path, "init")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "Test")


def test_parse_repo_request_accepts_find_files():
    parsed = parse_repo_request(json.dumps({
        "tool": "find_files",
        "pattern": "PlanCard",
        "path": "frontend",
    }))
    assert parsed["tool"] == "find_files"
    assert parsed["pattern"] == "PlanCard"
    assert parsed["path"] == "frontend"


def test_find_files_substring_case_insensitive(tmp_path):
    root = tmp_path / "proj"
    _init_repo(root)
    (root / "src").mkdir()
    (root / "src" / "PlanCard.tsx").write_text("export {}", encoding="utf-8")
    (root / "src" / "Other.tsx").write_text("export {}", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "add")
    out = _find_files(str(root), "plancard")
    assert "src/PlanCard.tsx" in out
    assert "Other.tsx" not in out


def test_find_files_glob(tmp_path):
    root = tmp_path / "proj"
    _init_repo(root)
    (root / "a.ts").write_text("", encoding="utf-8")
    (root / "b.js").write_text("", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "add")
    out = _find_files(str(root), "*.ts")
    assert "a.ts" in out
    assert "b.js" not in out


def test_find_files_path_scope(tmp_path):
    root = tmp_path / "proj"
    _init_repo(root)
    (root / "frontend").mkdir()
    (root / "backend").mkdir()
    (root / "frontend" / "App.tsx").write_text("", encoding="utf-8")
    (root / "backend" / "App.tsx").write_text("", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "add")
    out = _find_files(str(root), "App", prefix="frontend")
    assert "frontend/App.tsx" in out
    assert "backend/App.tsx" not in out


def test_find_files_untracked_in_git_repo(tmp_path):
    root = tmp_path / "proj"
    _init_repo(root)
    (root / "tracked.py").write_text("x", encoding="utf-8")
    _git(root, "add", "tracked.py")
    _git(root, "commit", "-m", "t")
    (root / "new_only.py").write_text("y", encoding="utf-8")
    out = _find_files(str(root), "new_only")
    assert "new_only.py" in out


def test_find_files_non_git_folder(tmp_path):
    root = tmp_path / "plain"
    root.mkdir()
    (root / "Foo.py").write_text("", encoding="utf-8")
    out = _find_files(str(root), "foo")
    assert "Foo.py" in out


def test_find_files_caps_at_fifty(tmp_path):
    root = tmp_path / "many"
    root.mkdir()
    from services.limits import REPO_FIND_MAX

    for i in range(REPO_FIND_MAX + 10):
        (root / f"match_{i:04d}.txt").write_text("", encoding="utf-8")
    out = _find_files(str(root), "match_")
    lines = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith("...")]
    assert len(lines) == REPO_FIND_MAX
    assert "10 more" in out
    assert f'"offset": {REPO_FIND_MAX}' in out
    second = _find_files(str(root), "match_", "", offset=REPO_FIND_MAX)
    assert len([ln for ln in second.splitlines() if ln.strip()]) == 10


def test_search_repo_case_insensitive_git(tmp_path):
    root = tmp_path / "searchgit"
    _init_repo(root)
    (root / "app.py").write_text("def MySymbol(): pass\n", encoding="utf-8")
    _git(root, "add", "app.py")
    _git(root, "commit", "-m", "add")
    out = _search(str(root), ["mysymbol"])
    assert "app.py" in out
    assert "MySymbol" in out or "mysymbol" in out.lower()


def test_read_repo_file_missing_path(monkeypatch, tmp_path):
    root = tmp_path / "repo"
    _init_repo(root)
    (root / "real.py").write_text("ok\n", encoding="utf-8")
    _git(root, "add", "real.py")
    _git(root, "commit", "-m", "add")
    repo = {
        "id": "r1",
        "root_path": str(root),
        "user_id": "u1",
        "name": "demo",
    }
    monkeypatch.setattr(
        "services.repo_tools.session_repo",
        lambda _sid: repo,
    )
    text = execute_repo_tool("s1", "u1", {"tool": "read_repo_file", "path": "nope.py"})
    assert "No such file: nope.py" in text
    assert "find_files" in text