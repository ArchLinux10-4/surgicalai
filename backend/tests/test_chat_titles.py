"""Tests for automatic chat titling.

Covers ``title_from_prompt`` (pure text -> title) and
``name_session_from_prompt`` (writes the title to ``chat_sessions``).

The database tests run against an in-memory SQLite database that has a
``chat_sessions`` table shaped like the application's table: a text primary
key, an owning user, a nullable ``title`` and timestamps. If the schema in
``backend/database.py`` changes, update ``SCHEMA`` below to match.

Assumed signatures:
    title_from_prompt(prompt) -> Optional[str]
    name_session_from_prompt(conn, session_id, prompt) -> truthy when renamed
"""

from __future__ import annotations

import sqlite3
import time

import pytest

try:  # pragma: no cover - import path depends on how pytest is invoked
    from backend.services import chat_titles
except ImportError:  # pragma: no cover
    from services import chat_titles  # type: ignore

title_from_prompt = chat_titles.title_from_prompt
name_session_from_prompt = chat_titles.name_session_from_prompt


SCHEMA = """
CREATE TABLE chat_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


# --------------------------------------------------------------------------- #
# Helpers / fixtures
# --------------------------------------------------------------------------- #


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.execute(SCHEMA)
    connection.commit()
    yield connection
    try:
        connection.close()
    except sqlite3.Error:
        pass


def add_session(conn, session_id, title=None, user_id="user-1"):
    conn.execute(
        "INSERT INTO chat_sessions (id, user_id, title) VALUES (?, ?, ?)",
        (session_id, user_id, title),
    )
    conn.commit()


def get_title(conn, session_id):
    row = conn.execute(
        "SELECT title FROM chat_sessions WHERE id = ?", (session_id,)
    ).fetchone()
    assert row is not None, f"session {session_id!r} missing"
    return row[0]


# --------------------------------------------------------------------------- #
# Schema wiring
# --------------------------------------------------------------------------- #


def test_module_targets_chat_sessions_table():
    assert chat_titles.CHATS_TABLE == "chat_sessions"
    assert chat_titles.CHAT_ID_COLUMN == "id"
    assert chat_titles.CHAT_TITLE_COLUMN == "title"


# --------------------------------------------------------------------------- #
# title_from_prompt
# --------------------------------------------------------------------------- #


def test_simple_prompt_becomes_title():
    assert title_from_prompt("Fix the login bug") == "Fix the login bug"


def test_surrounding_whitespace_is_trimmed():
    assert title_from_prompt("   Explain Docker networking   ") == "Explain Docker networking"


def test_internal_whitespace_is_not_left_ragged():
    title = title_from_prompt("Explain    Docker \t networking")
    assert title is not None
    assert "  " not in title
    assert "\t" not in title


@pytest.mark.parametrize("prompt", ["", "   ", "\n\n", "\t \n"])
def test_blank_prompt_gives_no_title(prompt):
    assert not title_from_prompt(prompt)


@pytest.mark.parametrize(
    "prompt",
    ["hi", "Hello", "hey there", "thanks", "ok", "test", "Good morning", "hello!!!"],
)
def test_greeting_or_filler_prompts_are_skipped(prompt):
    assert not title_from_prompt(prompt)


@pytest.mark.parametrize("prompt", ["???", "...", "!!!", "---", "#"])
def test_punctuation_only_prompt_gives_no_title(prompt):
    assert not title_from_prompt(prompt)


def test_greeting_followed_by_real_question_is_still_a_title():
    title = title_from_prompt("Hi, how do I deploy to Railway?")
    assert title
    assert "deploy" in title.lower()


def test_markdown_heading_marker_is_stripped():
    assert title_from_prompt("# Fix the login bug") == "Fix the login bug"


def test_list_marker_is_stripped():
    assert title_from_prompt("- Summarize the Vercel logs") == "Summarize the Vercel logs"


def test_multiline_prompt_uses_first_meaningful_line():
    title = title_from_prompt("\n\nRefactor the chat router\nIt has too many branches.")
    assert title == "Refactor the chat router"


def test_inline_markdown_is_not_kept_in_title():
    title = title_from_prompt("Why does `useDeployActivity` re-render?")
    assert title
    assert "`" not in title
    assert "useDeployActivity" in title


def test_title_never_exceeds_max_length():
    prompt = "Please explain how the deployment watcher polls Railway and Vercel " * 10
    title = title_from_prompt(prompt)
    assert title
    assert len(title) <= chat_titles.MAX_TITLE_LENGTH
    assert title.startswith("Please explain")


def test_long_unbroken_word_is_still_bounded():
    title = title_from_prompt("a" * 500)
    assert title
    assert len(title) <= chat_titles.MAX_TITLE_LENGTH


def test_prompt_exactly_at_max_length_is_kept_whole():
    prompt = ("word " * 20).strip()[: chat_titles.MAX_TITLE_LENGTH].strip()
    title = title_from_prompt(prompt)
    assert title == prompt


def test_unicode_prompt_is_supported():
    title = title_from_prompt("Résumé du déploiement Vercel")
    assert title == "Résumé du déploiement Vercel"


def test_title_from_prompt_is_deterministic():
    prompt = "Add pagination to the sidebar chat list"
    assert title_from_prompt(prompt) == title_from_prompt(prompt)


def _pasted(text):
    return f"<!--PASTED_BLOCK id=ab12 chars={len(text)}-->{text}<!--/PASTED_BLOCK-->"


@pytest.mark.parametrize("typed", ["", "hi\n\n"])
def test_paste_is_titled_from_its_text_not_its_marker(typed):
    prompt = typed + _pasted("TypeError: x is undefined\n    at render (App.tsx:10)")
    assert title_from_prompt(prompt) == "TypeError: x is undefined"


def test_typed_text_wins_over_a_paste():
    assert title_from_prompt("why does this crash\n\n" + _pasted("Traceback")) == "why does this crash"


@pytest.mark.parametrize("prompt", [
    "why is get_setting failing",
    "fix __init__.py imports",
    "404 error on login",
    ".env is not loading",
    "3 tests fail on CI",
    "lint all *.ts files",
    "search src/**/*.py for todos",
])
def test_code_and_numbers_survive(prompt):
    assert title_from_prompt(prompt) == prompt


def test_bold_and_numbered_list_markers_are_stripped():
    assert title_from_prompt("1. Fix the **login** bug") == "Fix the login bug"


@pytest.mark.parametrize("prompt", ["**a " * 20_000, "<!--PASTED_BLOCK " * 5_000, "a" * 1_000_000])
def test_huge_line_is_titled_quickly(prompt):
    started = time.perf_counter()
    title_from_prompt(prompt)
    assert time.perf_counter() - started < 1.0


def test_non_latin_prompt_is_titled():
    assert title_from_prompt("Почему падает деплой") == "Почему падает деплой"


# --------------------------------------------------------------------------- #
# name_session_from_prompt
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "existing",
    [None, "New Chat", "new chat", "  Untitled  ", "Untitled chat", "New Conversation"],
)
def test_unnamed_session_gets_named(conn, existing):
    add_session(conn, "s1", title=existing)

    result = name_session_from_prompt(conn, "s1", "Fix the login bug")

    assert result
    assert get_title(conn, "s1") == "Fix the login bug"


def test_custom_title_is_not_overwritten(conn):
    add_session(conn, "s1", title="My own name")

    result = name_session_from_prompt(conn, "s1", "Fix the login bug")

    assert not result
    assert get_title(conn, "s1") == "My own name"


def test_session_is_named_only_once(conn):
    add_session(conn, "s1")

    name_session_from_prompt(conn, "s1", "Fix the login bug")
    name_session_from_prompt(conn, "s1", "Now explain Kubernetes")

    assert get_title(conn, "s1") == "Fix the login bug"


def test_filler_prompt_leaves_session_unnamed(conn):
    add_session(conn, "s1")

    result = name_session_from_prompt(conn, "s1", "hello")

    assert not result
    assert get_title(conn, "s1") is None


def test_next_meaningful_prompt_names_session_after_filler(conn):
    add_session(conn, "s1")

    name_session_from_prompt(conn, "s1", "hi")
    name_session_from_prompt(conn, "s1", "Why is my Railway deploy failing?")

    assert get_title(conn, "s1") == "Why is my Railway deploy failing?"


def test_blank_prompt_leaves_session_unnamed(conn):
    add_session(conn, "s1", title="New Chat")

    result = name_session_from_prompt(conn, "s1", "   ")

    assert not result
    assert get_title(conn, "s1") == "New Chat"


def test_unknown_session_is_a_noop(conn):
    add_session(conn, "s1")

    result = name_session_from_prompt(conn, "does-not-exist", "Fix the login bug")

    assert not result
    assert get_title(conn, "s1") is None
    count = conn.execute("SELECT COUNT(*) FROM chat_sessions").fetchone()[0]
    assert count == 1


def test_only_target_session_is_renamed(conn):
    add_session(conn, "s1", user_id="user-1")
    add_session(conn, "s2", user_id="user-2")

    name_session_from_prompt(conn, "s1", "Fix the login bug")

    assert get_title(conn, "s1") == "Fix the login bug"
    assert get_title(conn, "s2") is None


def test_long_prompt_is_stored_within_max_length(conn):
    add_session(conn, "s1")

    name_session_from_prompt(conn, "s1", "Explain the deployment watcher in detail " * 20)

    stored = get_title(conn, "s1")
    assert stored
    assert len(stored) <= chat_titles.MAX_TITLE_LENGTH


def test_prompt_is_bound_as_parameter_not_interpolated(conn):
    add_session(conn, "s1")
    hostile = "Robert'); DROP TABLE chat_sessions;-- what is this"

    name_session_from_prompt(conn, "s1", hostile)

    # Table still exists and the row is still there.
    assert conn.execute("SELECT COUNT(*) FROM chat_sessions").fetchone()[0] == 1
    stored = get_title(conn, "s1")
    assert stored is None or "DROP TABLE" in stored or stored.startswith("Robert")


def test_hostile_session_id_is_bound_as_parameter(conn):
    add_session(conn, "s1")

    name_session_from_prompt(conn, "s1' OR '1'='1", "Fix the login bug")

    assert get_title(conn, "s1") is None


# --------------------------------------------------------------------------- #
# Transaction contract: never commit, rollback or close
# --------------------------------------------------------------------------- #


def test_rename_is_visible_on_same_connection_before_commit(conn):
    add_session(conn, "s1")

    name_session_from_prompt(conn, "s1", "Fix the login bug")

    assert get_title(conn, "s1") == "Fix the login bug"
    assert conn.in_transaction


def test_caller_rollback_discards_the_title(conn):
    add_session(conn, "s1")

    name_session_from_prompt(conn, "s1", "Fix the login bug")
    conn.rollback()

    assert get_title(conn, "s1") is None


def test_caller_commit_persists_the_title(tmp_path):
    db_path = tmp_path / "chat.db"
    writer = sqlite3.connect(db_path)
    writer.execute(SCHEMA)
    writer.execute("INSERT INTO chat_sessions (id, user_id) VALUES ('s1', 'user-1')")
    writer.commit()

    name_session_from_prompt(writer, "s1", "Fix the login bug")

    # A second connection must not see the title until the caller commits.
    reader = sqlite3.connect(db_path)
    try:
        before = reader.execute("SELECT title FROM chat_sessions WHERE id = 's1'").fetchone()[0]
        assert before is None

        writer.commit()

        after = reader.execute("SELECT title FROM chat_sessions WHERE id = 's1'").fetchone()[0]
        assert after == "Fix the login bug"
    finally:
        reader.close()
        writer.close()


def test_connection_is_left_open(conn):
    add_session(conn, "s1")

    name_session_from_prompt(conn, "s1", "Fix the login bug")

    # Would raise sqlite3.ProgrammingError if the helper had closed it.
    assert conn.execute("SELECT 1").fetchone() == (1,)


def test_noop_does_not_commit_pending_caller_work(conn):
    add_session(conn, "s1", title="Custom")
    conn.execute("UPDATE chat_sessions SET user_id = 'changed' WHERE id = 's1'")

    name_session_from_prompt(conn, "s1", "Fix the login bug")
    conn.rollback()

    user_id = conn.execute("SELECT user_id FROM chat_sessions WHERE id = 's1'").fetchone()[0]
    assert user_id == "user-1"
