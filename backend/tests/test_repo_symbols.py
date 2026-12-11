"""Symbol index for an open folder."""
import os
import sqlite3
import threading
import time

import pytest

import database
from services import repo_symbols
from services.repo_symbols import find_symbol, outline, refresh


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(database, "DB_DIR", state)  # never the real ~/.surgicalai
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "cards.py").write_text(
        "class PlanCard:\n    def render(self):\n        return 1\n\n"
        "def build_plan_card():\n    return PlanCard()\n", encoding="utf-8")
    (root / "src" / "other.py").write_text("def helper():\n    return 2\n", encoding="utf-8")
    (root / "notes.txt").write_text("not code\n", encoding="utf-8")
    repo_symbols._threads.clear()
    repo_symbols._fresh_until.clear()
    repo_symbols._incomplete.clear()
    return {"id": "r1", "root_path": str(root), "user_id": "u", "name": "proj"}


def test_find_symbol_lists_definitions_exact_name_first(repo):
    out = find_symbol(repo, "PlanCard", background=False)
    lines = out.splitlines()
    assert lines[0].startswith("src/cards.py:1")
    assert lines[0].split()[1] == "class" and lines[0].endswith("PlanCard")


def test_a_name_that_is_a_part_of_a_snake_case_symbol_finds_it(repo):
    # unicode61 splits on underscores, so a word inside the name matches.
    assert "build_plan_card" in find_symbol(repo, "plan", background=False)


def test_prefix_match_and_path_filter(repo):
    assert "helper" in find_symbol(repo, "hel", background=False)
    assert "No symbol named" in find_symbol(repo, "PlanCard", prefix="nowhere", background=False)


def test_names_that_break_fts5_syntax_do_not_raise(repo):
    for name in ("use-browser", "$el", 'say "hi"', "a b", "*", "x:y"):
        out = find_symbol(repo, name, background=False)
        assert isinstance(out, str)


def test_second_refresh_parses_nothing_and_a_touched_file_parses_once(repo):
    assert refresh(repo) == 2  # notes.txt is not code
    assert refresh(repo) == 0
    other = os.path.join(repo["root_path"], "src", "other.py")
    with open(other, "a", encoding="utf-8") as handle:
        handle.write("\ndef added_later():\n    pass\n")
    assert refresh(repo) == 1
    repo_symbols._fresh_until.clear()
    assert "added_later" in find_symbol(repo, "added_later", background=False)


def test_a_deleted_file_loses_its_rows(repo):
    refresh(repo)
    os.remove(os.path.join(repo["root_path"], "src", "other.py"))
    refresh(repo)
    conn = sqlite3.connect(str(database.DB_DIR / "symbol-index" / "r1.db"))
    try:
        assert conn.execute("SELECT count(*) FROM symbols WHERE path='src/other.py'").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM symbols_fts WHERE symbols_fts MATCH 'helper'").fetchone()[0] == 0
    finally:
        conn.close()


def test_a_truncated_file_list_never_deletes_what_it_did_not_see(repo, monkeypatch):
    refresh(repo)
    import services.repo_tools as rt
    monkeypatch.setattr(rt, "_all_files", lambda root, prefix, limit=0: (["src/cards.py"], 3))
    refresh(repo)
    repo_symbols._fresh_until.clear()
    assert "helper" in find_symbol(repo, "helper", background=False)


def test_remove_index_deletes_both_indexes_and_tolerates_missing_files(repo):
    from services.repo_symbols import index_files, remove_index
    remove_index("r1")  # nothing exists yet: must not raise
    sym = database.DB_DIR / "symbol-index" / "r1.db"
    wal = database.DB_DIR / "semantic-index" / "r1.db-wal"
    other = database.DB_DIR / "symbol-index" / "r2.db"
    for p in (sym, wal, other):
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(b"x")
    assert sym in index_files("r1") and wal in index_files("r1")
    remove_index("r1")
    assert not sym.exists() and not wal.exists()
    assert other.exists()


def test_a_missing_folder_does_not_wipe_the_index(repo):
    refresh(repo)

    def rows():
        conn = sqlite3.connect(str(database.DB_DIR / "symbol-index" / "r1.db"))
        try:
            return (conn.execute("SELECT count(*) FROM symbols").fetchone()[0],
                    conn.execute("SELECT count(*) FROM indexed_files").fetchone()[0])
        finally:
            conn.close()

    before = rows()
    assert before[0] > 0 and before[1] == 2
    good = repo["root_path"]
    repo["root_path"] = good + "-unmounted"
    assert refresh(repo) == 0
    # Read the database itself: a later refresh of the restored folder would
    # quietly re-index and hide a wipe.
    assert rows() == before


def test_budget_stop_is_recorded_so_the_background_finishes_the_job(repo):
    assert refresh(repo, budget_files=1) == 1
    assert repo_symbols._incomplete["r1"] is True
    assert refresh(repo, budget_files=1500) == 1
    assert repo_symbols._incomplete["r1"] is False


def test_while_the_background_is_running_lookup_skips_the_write_and_says_so(repo, monkeypatch):
    release = threading.Event()
    worker = threading.Thread(target=release.wait, daemon=True)
    worker.start()
    repo_symbols._threads["r1"] = worker
    calls = []
    monkeypatch.setattr(repo_symbols, "refresh", lambda *a, **k: calls.append(1) or 0)
    out = find_symbol(repo, "PlanCard", background=False)
    release.set()
    assert calls == []
    assert "still being built" in out and "search_repo" in out


def test_a_small_repo_finishes_in_the_foreground_without_a_background_thread(repo):
    out = find_symbol(repo, "PlanCard")
    assert "still being built" not in out
    assert "r1" not in repo_symbols._threads


def test_the_background_thread_indexes_a_repo_the_foreground_could_not(repo, monkeypatch):
    real = repo_symbols.refresh
    monkeypatch.setattr(repo_symbols, "refresh",
                        lambda r, budget_files=1, budget_s=3.0: real(r, budget_files=1, budget_s=budget_s))
    find_symbol(repo, "PlanCard")
    worker = repo_symbols._threads.get("r1")
    assert worker is not None
    worker.join(timeout=20)
    assert not worker.is_alive()
    repo_symbols._fresh_until.clear()
    monkeypatch.setattr(repo_symbols, "refresh", real)
    assert "helper" in find_symbol(repo, "helper", background=False)


def test_outline_works_before_any_index_exists(repo):
    out = outline(repo["root_path"], "src/cards.py")
    assert out.startswith("src/cards.py (")
    assert "PlanCard" in out and "PlanCard.render" in out
    assert not (database.DB_DIR / "symbol-index").exists()


def test_outline_messages_and_path_safety(repo):
    assert "needs a path" in outline(repo["root_path"], "")
    assert "No such file" in outline(repo["root_path"], "src/missing.py")
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        outline(repo["root_path"], "../etc/passwd")
