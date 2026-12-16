"""read_lints runner: high-signal findings, no chat mutation, caps and cache."""
import threading
from pathlib import Path

import pytest

from services import repo_lints as rl
from services.repo_lints import clear_lint_cache, lint_paths


@pytest.fixture(autouse=True)
def _reset_cache():
    clear_lint_cache()
    yield
    clear_lint_cache()


@pytest.fixture()
def folder(tmp_path):
    (tmp_path / "ok.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "bad.py").write_text("x = missing_name()\n", encoding="utf-8")
    (tmp_path / "unused.py").write_text("import os\nx = 1\n", encoding="utf-8")
    (tmp_path / "ok.js").write_text("const x = 1;\n", encoding="utf-8")
    (tmp_path / "bad.jsx").write_text("const x = {\n", encoding="utf-8")
    (tmp_path / "style.css").write_text("body { color: red; }\n", encoding="utf-8")
    (tmp_path / "bin.dat").write_bytes(b"\x00\x01\x02binary")
    return {"id": "r1", "root_path": str(tmp_path), "user_id": "u1"}


def test_valid_python_and_js_are_clean(folder):
    note = lint_paths(folder, ["ok.py", "ok.js"])
    assert "ok.py: no errors found" in note
    assert "ok.js: no errors found" in note
    assert "Not checked: types" in note
    assert "Fix the ones your edit introduced" not in note


def test_undefined_name_reported_unused_import_not(folder):
    note = lint_paths(folder, ["bad.py", "unused.py"])
    assert "undefined name" in note.lower()
    assert "bad.py:" in note
    assert "unused.py: no errors found" in note
    assert "imported but unused" not in note.lower()
    assert "Fix the ones your edit introduced" in note


def test_broken_jsx_reported_css_skipped(folder):
    note = lint_paths(folder, ["bad.jsx", "style.css"])
    assert "bad.jsx: no errors found" not in note
    assert "Syntax error" in note or "bad.jsx:1:" in note or "bad.jsx:0:" in note
    assert "style.css: not checked (type not supported)" in note


def test_outside_folder_and_missing_and_binary(folder, tmp_path):
    outside = tmp_path.parent / "outside_secret.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    note = lint_paths(folder, ["../outside_secret.py", "nope.py", "bin.dat"])
    assert "outside the open folder" in note
    assert "nope.py: no such file" in note
    assert "bin.dat: looks binary" in note


def test_symlink_escape_refused(folder, tmp_path):
    outside = tmp_path.parent / "secret_escape.py"
    outside.write_text("secret = True\n", encoding="utf-8")
    link = Path(folder["root_path"]) / "escape.py"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink not permitted")
    note = lint_paths(folder, ["escape.py"])
    assert "outside the open folder" in note or "could not be read" in note or "no such file" in note
    assert "secret = True" not in note


def test_empty_paths_and_cap_of_ten(folder, tmp_path):
    assert lint_paths(folder, []) == rl._EMPTY_PATHS
    assert lint_paths(folder, None) == rl._EMPTY_PATHS
    for i in range(12):
        (tmp_path / f"f{i}.py").write_text("x = 1\n", encoding="utf-8")
    note = lint_paths(folder, [f"f{i}.py" for i in range(12)])
    assert "Only the first 10 paths were checked." in note
    assert "Checked 10 file(s)." in note


def test_too_large_skipped(folder, tmp_path, monkeypatch):
    monkeypatch.setattr(rl, "_unreadable_reason", lambda p: "too_large")
    # Still need a real file for is_file(); reason is forced.
    note = lint_paths(folder, ["ok.py"])
    assert "too large to check" in note


def test_chat_copy_differs_reports_only_introduced(folder):
    # Disk already has one undefined name; the chat copy adds a second.
    Path(folder["root_path"], "ok.py").write_text("a = old_problem()\n", encoding="utf-8")
    chat = "a = old_problem()\nb = new_problem()\n"
    note = lint_paths(folder, ["ok.py"], content_lookup={"ok.py": chat})
    assert "new_problem" in note
    assert "old_problem" not in note
    assert "Fix the ones your edit introduced" in note


def test_chat_copy_that_only_fixes_things_reports_clean(folder):
    Path(folder["root_path"], "ok.py").write_text("a = old_problem()\n", encoding="utf-8")
    note = lint_paths(folder, ["ok.py"], content_lookup={"ok.py": "a = 1\n"})
    assert "ok.py: no errors found" in note


def test_content_lookup_is_matched_by_exact_path_not_basename(folder, tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "same.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "same.py").write_text("x = 1\n", encoding="utf-8")
    # The chat holds a broken copy of a *different* file called same.py.
    note = lint_paths(folder, ["sub/same.py"], content_lookup={"same.py": "x = nope()\n"})
    assert "sub/same.py: no errors found" in note


def test_repeat_notice_is_per_chat_not_per_folder(folder):
    first = lint_paths(folder, ["bad.py"], session_id="chat-a")
    other_chat = lint_paths(folder, ["bad.py"], session_id="chat-b")
    same_chat = lint_paths(folder, ["bad.py"], session_id="chat-a")
    assert rl._REPEAT_PREFIX not in first
    assert rl._REPEAT_PREFIX not in other_chat
    assert same_chat.startswith(rl._REPEAT_PREFIX)


def test_cache_keeps_hashes_only_no_text(folder):
    lint_paths(folder, ["bad.py"], session_id="s")
    with rl._seen_lock:
        assert all(v is True for v in rl._seen.values())
        flat = " ".join(str(k) for k in rl._seen)
    assert "missing_name" not in flat and "undefined name" not in flat


def test_chat_copy_equal_reports_all_kept(folder):
    Path(folder["root_path"], "bad.py").write_text("x = missing()\n", encoding="utf-8")
    note = lint_paths(
        folder, ["bad.py"], content_lookup={"bad.py": "x = missing()\n"},
    )
    assert "undefined name" in note.lower()


def test_content_lookup_unchanged_and_disk_unchanged(folder):
    lookup = {"ok.py": "x = 1\n"}
    before = dict(lookup)
    disk_before = Path(folder["root_path"], "ok.py").read_text(encoding="utf-8")
    lint_paths(folder, ["ok.py", "bad.py"], content_lookup=lookup)
    assert lookup == before
    assert Path(folder["root_path"], "ok.py").read_text(encoding="utf-8") == disk_before


def test_repeat_unchanged_file_gets_prefix_changed_does_not(folder):
    first = lint_paths(folder, ["bad.py"])
    second = lint_paths(folder, ["bad.py"])
    assert rl._REPEAT_PREFIX not in first
    assert second.startswith(rl._REPEAT_PREFIX)
    Path(folder["root_path"], "bad.py").write_text("y = other_missing()\n", encoding="utf-8")
    third = lint_paths(folder, ["bad.py"])
    assert not third.startswith(rl._REPEAT_PREFIX)
    assert "other_missing" in third or "undefined name" in third.lower()


def test_cache_caps_at_512_and_is_thread_safe(folder, tmp_path):
    for i in range(520):
        (tmp_path / f"c{i}.py").write_text("x = 1\n", encoding="utf-8")

    def worker(start):
        for i in range(start, start + 260):
            lint_paths(folder, [f"c{i}.py"])

    t1 = threading.Thread(target=worker, args=(0,))
    t2 = threading.Thread(target=worker, args=(260,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    with rl._seen_lock:
        assert len(rl._seen) <= rl._CACHE_MAX


def test_time_budget_lists_remaining(folder, tmp_path):
    for i in range(5):
        (tmp_path / f"t{i}.py").write_text("x = 1\n", encoding="utf-8")
    ticks = [0.0]

    def clock():
        # First call (started), then after first file jump past budget.
        ticks[0] += 1.0
        return ticks[0] * 10.0

    note = lint_paths(
        folder, [f"t{i}.py" for i in range(5)], budget_s=6.0, clock=clock,
    )
    assert "Not checked, time limit:" in note
    assert "Checked 1 file(s)." in note


def test_undefined_name_is_reported_after_many_unused_imports(tmp_path):
    """read_lints used to say "no errors found" here: the linter kept the first 8 findings,
    all unused imports, and the filter then dropped them."""
    source = "".join(f"import mod_{i}\n" for i in range(12)) + "\n\ndef go():\n    return zz_missing()\n"
    (tmp_path / "many.py").write_text(source, encoding="utf-8")
    folder = {"id": "r1", "root_path": str(tmp_path), "user_id": "u1"}

    note = lint_paths(folder, ["many.py"])

    assert "many.py: no errors found" not in note
    assert "undefined name" in note.lower()
