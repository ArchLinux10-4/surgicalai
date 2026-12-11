"""search_repo on ripgrep: argv, paging, path safety, and the no-rg fallback."""
import json
import shutil

import pytest
from fastapi import HTTPException

from services import repo_tools
from services.repo_tools import (
    _page_hits,
    _search,
    build_rg_argv,
    execute_repo_tool,
    parse_repo_request,
)

needs_rg = pytest.mark.skipif(not shutil.which("rg"), reason="ripgrep not installed")


# ── argv ─────────────────────────────────────────────────────────────────────

def test_argv_literal_terms_default_excludes_and_no_scope():
    argv = build_rg_argv("rg", terms=["a", "b"])
    assert argv[0] == "rg" and "--null" in argv
    assert "--fixed-strings" in argv and "--smart-case" in argv
    assert argv.count("--regexp") == 2
    assert "!*.jsonl" in argv and "!*.log" in argv
    assert "--" not in argv


def test_argv_regex_glob_context_files_only_case_scope():
    argv = build_rg_argv("rg", regex=r"def \w+", globs=["*.py"], context=3,
                         case="sensitive", files_only=True, scope="src")
    assert "--fixed-strings" not in argv
    assert argv[argv.index("--regexp") + 1] == r"def \w+"
    assert "--case-sensitive" in argv and "--files-with-matches" in argv
    assert argv[argv.index("--context") + 1] == "3"
    # An explicit glob replaces the default log excludes.
    assert "*.py" in argv and "!*.jsonl" not in argv
    assert argv[-2:] == ["--", "src"]


def test_argv_context_is_clamped():
    argv = build_rg_argv("rg", terms=["x"], context=500)
    assert argv[argv.index("--context") + 1] == "10"


# ── pager ────────────────────────────────────────────────────────────────────

def _m(path, n, text="hit"):
    return f"{path}\0{n}:{text}"


def _c(path, n, text="ctx"):
    return f"{path}\0{n}-{text}"


def test_page_counts_matches_not_context_and_keeps_context_with_its_match():
    lines = [_c("a.py", 1), _m("a.py", 2), _c("a.py", 3), "--",
             _c("b.py", 9), _m("b.py", 10)]
    kept, shown, total, files, more = _page_hits(
        lines, offset=0, max_hits=10, per_file=50, max_chars=10_000)
    assert (shown, total, files, more) == (2, 2, 2, False)
    assert kept == ["a.py:1-ctx", "a.py:2:hit", "a.py:3-ctx", "b.py:9-ctx", "b.py:10:hit"]


def test_page_offset_and_max_hits_report_more():
    lines = [_m("a.py", i) for i in range(1, 11)]
    kept, shown, total, _f, more = _page_hits(
        lines, offset=2, max_hits=3, per_file=50, max_chars=10_000)
    assert [k.split(":")[1] for k in kept] == ["3", "4", "5"]
    assert (shown, total, more) == (3, 10, True)


def test_page_per_file_cap_and_char_budget():
    lines = [_m("a.py", i) for i in range(1, 8)] + [_m("b.py", 1)]
    _k, _s, total, files, _m_ = _page_hits(
        lines, offset=0, max_hits=100, per_file=3, max_chars=10_000)
    assert (total, files) == (4, 2)
    kept, shown, _t, _f, more = _page_hits(
        [_m("a.py", i, "x" * 50) for i in range(1, 30)],
        offset=0, max_hits=100, per_file=100, max_chars=300)
    assert more and shown == len(kept) < 29


def test_page_filename_that_looks_like_a_line_number_is_safe():
    kept, shown, *_ = _page_hits(
        [_m("y-1-z.py", 5), _c("y-1-z.py", 6)], offset=0, max_hits=9,
        per_file=9, max_chars=1000)
    assert shown == 1 and kept[0].startswith("y-1-z.py:5:")


# ── real searches ────────────────────────────────────────────────────────────

@needs_rg
def test_regex_context_and_paging_end_to_end(tmp_path):
    (tmp_path / "a.py").write_text("x\n" * 3 + "def go_one():\n    pass\n" + "def go_two():\n", encoding="utf-8")
    out = _search(str(tmp_path), [], "", regex=r"def go_\w+", context=1)
    assert "a.py:4:def go_one" in out and "a.py:6:def go_two" in out
    assert "2 matches" in out or "of 2 in 1 files" in out
    page = _search(str(tmp_path), [], "", regex=r"def go_\w+", max_hits=1)
    assert "go_one" in page and "go_two" not in page
    assert '"offset": 1' in page
    nxt = _search(str(tmp_path), [], "", regex=r"def go_\w+", max_hits=1, offset=1)
    assert "go_two" in nxt and "go_one" not in nxt


@needs_rg
def test_all_terms_are_searched_past_one_noisy_term(tmp_path):
    (tmp_path / "noisy.txt").write_text("alpha\n" * 200, encoding="utf-8")
    (tmp_path / "quiet.py").write_text("omega = 1\n", encoding="utf-8")
    out = _search(str(tmp_path), ["alpha", "omega"])
    assert "quiet.py" in out


@needs_rg
def test_files_only_and_glob(tmp_path):
    (tmp_path / "a.py").write_text("needle\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("needle\n", encoding="utf-8")
    only = _search(str(tmp_path), ["needle"], files_only=True)
    assert set(only.split()) == {"a.py", "b.txt"}
    globbed = _search(str(tmp_path), ["needle"], globs=["*.py"])
    assert "a.py" in globbed and "b.txt" not in globbed


@needs_rg
def test_logs_are_skipped_by_default_but_a_glob_opts_back_in(tmp_path):
    (tmp_path / "a.py").write_text("needle\n", encoding="utf-8")
    (tmp_path / "run.jsonl").write_text("needle\n", encoding="utf-8")
    assert "run.jsonl" not in _search(str(tmp_path), ["needle"])
    assert "run.jsonl" in _search(str(tmp_path), ["needle"], globs=["*.jsonl"])


@needs_rg
def test_a_path_outside_the_folder_is_refused(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("needle\n", encoding="utf-8")
    with pytest.raises(HTTPException):
        _search(str(root), ["needle"], "../")


def test_a_bad_regex_is_reported_not_raised(tmp_path, monkeypatch):
    if not shutil.which("rg"):
        pytest.skip("ripgrep not installed")
    (tmp_path / "a.py").write_text("x\n", encoding="utf-8")
    assert "regex" in _search(str(tmp_path), [], "", regex="(unclosed").lower()


# ── no ripgrep: behave exactly as before ─────────────────────────────────────

def test_without_rg_terms_use_the_old_engine_and_regex_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(repo_tools, "ripgrep_path", lambda: "")
    (tmp_path / "app.py").write_text("MODEL_CATALOG = {}\n", encoding="utf-8")
    assert "app.py" in _search(str(tmp_path), ["MODEL_CATALOG"])
    assert "needs ripgrep" in _search(str(tmp_path), [], "", regex="MODEL.*")


# ── request parsing ──────────────────────────────────────────────────────────

def test_parse_new_fields_clamped_and_absent_when_unsent():
    plain = parse_repo_request(json.dumps({"tool": "search_repo", "terms": ["a"]}))
    for key in ("regex", "glob", "context", "max_hits", "offset", "case", "files_only"):
        assert key not in plain
    parsed = parse_repo_request(json.dumps({
        "tool": "search_repo", "regex": "x" * 900, "glob": "*.py", "context": 99,
        "max_hits": 10**9, "offset": "7", "case": "sensitive", "files_only": True,
    }))
    assert len(parsed["regex"]) == 400
    assert parsed["glob"] == ["*.py"]
    assert parsed["context"] == 10
    assert parsed["max_hits"] == repo_tools.REPO_SEARCH_MAX_HITS
    assert parsed["offset"] == 7 and parsed["case"] == "sensitive" and parsed["files_only"] is True
    assert parse_repo_request(json.dumps({"tool": "search_repo", "case": "weird"})).get("case") is None


def test_new_tools_are_known():
    assert parse_repo_request(json.dumps({"tool": "find_symbol", "pattern": "x"}))["tool"] == "find_symbol"
    assert parse_repo_request(json.dumps({"tool": "outline", "path": "a.py"}))["tool"] == "outline"


def test_traversal_through_the_tool_is_a_message_not_an_exception(tmp_path, monkeypatch):
    if not shutil.which("rg"):
        pytest.skip("ripgrep not installed")
    root = tmp_path / "proj"
    root.mkdir()
    monkeypatch.setattr(repo_tools, "session_repo",
                        lambda _sid: {"id": "r", "root_path": str(root), "user_id": "u", "name": "d"})
    text = execute_repo_tool("s", "u", {"tool": "search_repo", "terms": ["x"], "path": "../"})
    assert text.startswith("Repo tool failed")
