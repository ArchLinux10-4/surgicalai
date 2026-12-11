"""read_repo_file on a file over the 1 MB staging limit: windowed, never staged."""
import pytest

from services import repo_tools
from services.repo_tools import _read_disk_window, execute_repo_tool


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    info = {"id": "r1", "root_path": str(tmp_path), "user_id": "u", "name": "demo"}
    monkeypatch.setattr(repo_tools, "session_repo", lambda _sid: info)

    def _no_staging(*a, **k):  # staging a huge file would load it into every prompt
        raise AssertionError("stage_path must not be called for a huge file")

    monkeypatch.setattr(repo_tools, "stage_path", _no_staging)
    return tmp_path


def _write_lines(path, count, width=60):
    with open(path, "w", encoding="utf-8") as handle:
        for i in range(1, count + 1):
            handle.write(f"L{i:07d} " + "x" * width + "\n")


def test_huge_file_returns_a_window_and_names_the_next_line(repo):
    _write_lines(repo / "big.log.txt", 50_000)  # about 3 MB
    assert (repo / "big.log.txt").stat().st_size > 1_000_000
    staged = []
    text = execute_repo_tool("s", "u", {"tool": "read_repo_file", "path": "big.log.txt"},
                             session_files=staged)
    assert staged == []
    assert text.startswith("FILE: big.log.txt lines 1-")
    assert "not loaded into the chat" in text
    assert "L0000001" in text
    nxt = int(text.split("File continues at line ")[1].split(".")[0])
    assert 1 < nxt < 50_000
    again = execute_repo_tool("s", "u", {"tool": "read_repo_file", "path": "big.log.txt",
                                         "start_line": nxt})
    assert f"L{nxt:07d}" in again
    assert f"L{nxt - 1:07d}" not in again


def test_the_last_window_has_no_continuation(repo):
    _write_lines(repo / "big.txt", 30_000)
    text = execute_repo_tool("s", "u", {"tool": "read_repo_file", "path": "big.txt",
                                        "start_line": 29_990})
    assert "L0030000" in text
    assert "File continues" not in text


def test_start_line_past_the_end_is_a_message(repo):
    _write_lines(repo / "big.txt", 30_000)
    text = execute_repo_tool("s", "u", {"tool": "read_repo_file", "path": "big.txt",
                                        "start_line": 999_999})
    assert "past the end" in text


def test_a_huge_binary_file_is_refused(repo):
    (repo / "blob.bin").write_bytes(b"\x00" + b"a" * 2_000_000)
    text = execute_repo_tool("s", "u", {"tool": "read_repo_file", "path": "blob.bin"})
    assert "binary" in text


def test_disk_window_is_line_aligned_and_bounded(tmp_path):
    _write_lines(tmp_path / "f.txt", 1000, width=100)
    start, end, body, more = _read_disk_window(tmp_path / "f.txt", 10, max_chars=2000)
    assert start == 10 and more and end >= start
    assert len(body) <= 2000 + 120
    assert body.endswith("\n") and body.count("\n") == end - start + 1


def test_a_small_file_still_goes_through_staging(repo, monkeypatch):
    (repo / "small.py").write_text("print(1)\n", encoding="utf-8")
    seen = {}

    def _stage(session_id, user_id, repo_id, path):
        seen["path"] = path
        return {"id": "f1", "filename": path, "content": "print(1)\n", "base_sha": "x"}

    monkeypatch.setattr(repo_tools, "stage_path", _stage)
    text = execute_repo_tool("s", "u", {"tool": "read_repo_file", "path": "small.py"})
    assert seen["path"] == "small.py"
    assert "print(1)" in text and "Loaded into this chat" in text
