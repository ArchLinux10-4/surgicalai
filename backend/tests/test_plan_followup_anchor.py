"""A follow-up part finds the statement it was written about.

Session 53541a52 (14-step plan, step 1: ``auto_title_pending`` in ``backend/database.py``).
The step named the column in the SQLite and Postgres ``CREATE TABLE`` statements and in a
guarded ``ALTER``. The ALTER landed; the CREATE parts did not:

  * Postgres: the part's window (lines 969-1268) sat 40 lines past the CREATE (line 926), the
    editor wrote an ``old_code`` it could not see, nothing applied, and the part was dropped
    (``plan_followup_not_applicable``, ``unapplied: 1``). QA blocked the step (score 4).
  * SQLite: the window (484-783) also missed the CREATE (443). The editor anchored on the
    ``CREATE TABLE`` header alone and put the new column FIRST, ahead of ``id TEXT PRIMARY KEY``
    (QA: score 6, "positional access"), because it never saw the table body.

Two causes, both reproduced on the real file:

  1. The first edit was a line-range edit, with no old code. Every name in its new code was
     treated as "new", including ``chat_sessions``, ``table`` and ``exists``, and was erased
     from the next part's search terms, which left ``column``, ``next``, ``existing``.
  2. Even with the terms intact, a 40-line cluster of ``ALTER TABLE chat_sessions`` migrations
     outvotes the one ``CREATE TABLE IF NOT EXISTS chat_sessions`` line the part quotes.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services.pipeline.plan_window import (  # noqa: E402
    anchor_phrases,
    compute_plan_execute_window,
    names_introduced_by_edit,
    phrase_anchor_line,
    window_text_without_names,
)

PART = ("Add the `auto_title_pending` column definition to the `CREATE TABLE IF NOT EXISTS "
        "chat_sessions` statement in `_init_postgres`, next to the existing `repository_id` column")

SPLICE_NEW = (
    '        conn.execute("""\n'
    "            ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS repository_id TEXT\n"
    '        """)\n'
    '        conn.execute("""\n'
    "            ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS auto_title_pending INTEGER NOT NULL DEFAULT 0\n"
    '        """)'
)


def _init_db():
    """A 440-line symbol shaped like ``_init_postgres``: CREATE near the top, migrations below."""
    lines = ["def _init_db():", "    with conn:"]
    lines += ['        conn.execute("""',
              "            CREATE TABLE IF NOT EXISTS chat_sessions (",
              "                id TEXT PRIMARY KEY,",
              "                title TEXT NOT NULL DEFAULT 'New Chat',",
              "                message_count INTEGER DEFAULT 0,",
              "                repository_id TEXT",
              "            )",
              '        """)']
    for i in range(150):
        lines.append(f"        other_{i} = {i}")
    for col in ("user_id", "session_summary", "github_branch", "repository_id", "model", "mode"):
        lines += ['        conn.execute("""',
                  f"            ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS {col} TEXT",
                  '        """)']
    for i in range(250):
        lines.append(f"        tail_{i} = {i}")
    return lines


def _span(lines):
    return 1, len(lines)


# ── cause 1: names the edit did not create stay searchable ─────────────────

def test_a_line_range_edit_creates_only_the_names_that_are_new_to_the_symbol():
    symbol_after = "\n".join(_init_db()).replace(
        '        conn.execute("""\n            ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS repository_id TEXT\n        """)',
        SPLICE_NEW, 1)
    introduced = names_introduced_by_edit(json.dumps({"new_code": SPLICE_NEW}), symbol_after)
    assert introduced == {"auto_title_pending"}, introduced


def test_a_name_written_into_another_symbol_is_still_new_to_this_one():
    # the SQLite edit already wrote auto_title_pending elsewhere in the file; the text
    # judged is the edited symbol only
    symbol_after = "\n".join(_init_db()) + "\n" + SPLICE_NEW
    assert "auto_title_pending" in names_introduced_by_edit(json.dumps({"new_code": SPLICE_NEW}), symbol_after)


def test_an_edit_with_old_code_still_ignores_the_names_it_replaced():
    raw = json.dumps({"old_code": "total = price", "new_code": "total = price * qty_discount"})
    assert names_introduced_by_edit(raw, "x = 1\ntotal = price * qty_discount\n") == {"qty_discount"}


@pytest.mark.parametrize("raw", ["", "not json", "[]", json.dumps({"old_code": "a"})])
def test_an_unreadable_edit_introduces_nothing(raw):
    assert names_introduced_by_edit(raw, "a = 1") == set()


def test_when_the_new_code_cannot_be_found_every_new_name_still_counts():
    raw = json.dumps({"new_code": "alpha_name = beta_name"})
    assert names_introduced_by_edit(raw, "nothing here") == {"alpha_name", "beta_name"}


def test_a_span_that_writes_new_code_is_dropped_whole_not_half_erased():
    text = window_text_without_names(
        "Add `auto_title_pending INTEGER NOT NULL DEFAULT 0` to the `CREATE TABLE IF NOT EXISTS chat_sessions` statement",
        {"auto_title_pending"})
    assert "INTEGER" not in text and "`CREATE TABLE IF NOT EXISTS chat_sessions`" in text


def test_names_outside_backticks_are_still_blanked():
    assert window_text_without_names("Use alpha_flag near `SITE_A`", {"alpha_flag"}) == "Use  near `SITE_A`"


# ── cause 2: the statement the part quotes beats a cluster of its words ────

def test_without_the_statement_the_terms_alone_miss_the_create():
    """Control: the failing run's terms (the CREATE words erased) pick the migration cluster."""
    lines = _init_db()
    create = 4
    erased = PART.replace("auto_title_pending", "").replace("CREATE TABLE IF NOT EXISTS chat_sessions", "")
    win = compute_plan_execute_window(lines, 1, len(lines), erased)
    assert not win["phrase_anchored"] and not (win["ws"] + 1 <= create <= win["we"]), win


def test_even_with_every_term_intact_the_migration_cluster_outvotes_the_create():
    """Control: cause 2 on its own. Same words, no backticks, so no anchor."""
    lines = _init_db()
    create = 4
    plain = window_text_without_names(PART, {"auto_title_pending"}).replace("`", "")
    win = compute_plan_execute_window(lines, 1, len(lines), plain)
    assert not win["phrase_anchored"] and not (win["ws"] + 1 <= create <= win["we"]), win


def test_the_quoted_statement_is_in_the_window_even_among_migrations():
    lines = _init_db()
    text = window_text_without_names(PART, {"auto_title_pending"})
    win = compute_plan_execute_window(lines, 1, len(lines), text)
    create = 4
    assert win["phrase_anchored"] is True
    assert win["ws"] + 1 <= create <= win["we"] and win["we"] - win["ws"] <= 300


def test_a_quoted_phrase_on_many_lines_is_ignored():
    lines = _init_db()
    text = "Add a column next to the `ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS` migrations"
    assert phrase_anchor_line([l.lower() for l in lines], anchor_phrases(text)) is None


def test_a_quoted_phrase_that_is_not_in_the_symbol_falls_back_to_the_terms():
    lines = _init_db()
    win = compute_plan_execute_window(lines, 1, len(lines), "Add it to the `DROP TABLE nothing_like_this` statement near `tail_7`")
    assert win["phrase_anchored"] is False


def test_a_longer_name_is_not_the_quoted_name():
    lines = ["def f():", "    x = 1", "    CREATE TABLE IF NOT EXISTS chat_sessions_new (", "    y = 2"]
    assert phrase_anchor_line([l.lower() for l in lines], ["create table if not exists chat_sessions"]) is None


def test_single_word_names_are_not_phrases():
    assert anchor_phrases("After `MultiAgentShowcase`, call `closeMobileMenu`") == []


def test_phrases_ignore_case_and_spacing():
    lines = ["def f():", "    a = 1", "    Create   Table  If Not Exists  t (", "    b = 2"]
    assert phrase_anchor_line([l.lower() for l in lines], anchor_phrases("Add to `create table if not exists t`")) == 2


# ── the real loop: the part the model is asked to write sees its statement ──

def test_the_follow_up_part_is_shown_the_create_statement(monkeypatch):
    import services.pipeline.natural_pipeline as np_

    lines = _init_db()
    first_new = SPLICE_NEW
    src = "\n".join(lines).replace(
        '        conn.execute("""\n            ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS repository_id TEXT\n        """)',
        first_new, 1) + "\n"
    smap = np_.parser.parse(src, "db.py")
    seen = {}

    async def fake_part(*_a, **kw):
        seen["window"] = kw["window_description"]
        return json.dumps({"filename": "db.py", "symbol": "_init_db", "description": "p",
                           "old_code": "                repository_id TEXT\n            )",
                           "new_code": "                repository_id TEXT,\n                auto_title_pending INTEGER NOT NULL DEFAULT 0\n            )"})

    monkeypatch.setattr(np_, "_plan_part_edit", fake_part)
    unapplied: list = []
    extra, new, status = asyncio.run(np_._plan_step_followups(
        None, "m", filename="db.py", symbol_name="_init_db", description="d",
        first_raw=json.dumps({"filename": "db.py", "symbol": "_init_db", "new_code": first_new}),
        content=src, symbol_map=smap, user_request="u", chain_seq=1,
        unapplied=unapplied, arch_model="gpt-5.6-terra", preset_parts=[PART], rounds=1))

    assert "`CREATE TABLE IF NOT EXISTS chat_sessions`" in seen["window"], seen
    assert "auto_title_pending" not in seen["window"] and "`repository_id`" in seen["window"]
    assert len(extra) == 1 and unapplied == [] and "auto_title_pending INTEGER" in new


# ── a refusal is not "already done" (session 53541a52, Postgres CREATE) ─────
#
# Live replay on the real file with the window fixed: the editor now SAW the Postgres
# CREATE, found it has no `repository_id` column (the part's "next to the existing
# `repository_id` column" was the judge's wording, taken from the ALTER sentence of the
# plan), and answered "No change ... cannot be placed next to it" with old_code == new_code.
# That identical pair was counted as "this place already has the change".

def _noop(old):
    return {"old_code": old, "new_code": old}


def test_a_no_change_reply_that_lacks_the_new_column_is_not_satisfied():
    import services.pipeline.natural_pipeline as np_
    parsed = _noop("CREATE TABLE IF NOT EXISTS chat_sessions (\n    id TEXT PRIMARY KEY\n)")
    assert np_._noop_satisfies_part(parsed, PART, {"auto_title_pending"}) is False


def test_a_no_change_reply_that_already_holds_the_new_column_is_satisfied():
    import services.pipeline.natural_pipeline as np_
    parsed = _noop("CREATE TABLE IF NOT EXISTS chat_sessions (\n    id TEXT,\n    auto_title_pending INTEGER\n)")
    assert np_._noop_satisfies_part(parsed, PART, {"auto_title_pending"}) is True


def test_a_part_that_names_nothing_the_step_wrote_keeps_the_old_rule():
    import services.pipeline.natural_pipeline as np_
    assert np_._noop_satisfies_part(_noop("x = 1"), "Render it after `SITE_A`", {"alpha_flag"}) is True
    assert np_._noop_satisfies_part({"old_code": "a", "new_code": "b"}, PART, {"auto_title_pending"}) is False


def test_a_declined_part_is_reported_unapplied_not_done(monkeypatch):
    import services.pipeline.natural_pipeline as np_
    lines = _init_db()
    src = "\n".join(lines).replace(
        '        conn.execute("""\n            ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS repository_id TEXT\n        """)',
        SPLICE_NEW, 1) + "\n"
    smap = np_.parser.parse(src, "db.py")
    block = "            CREATE TABLE IF NOT EXISTS chat_sessions (\n                id TEXT PRIMARY KEY,"

    async def declines(*_a, **_kw):
        return json.dumps({"filename": "db.py", "symbol": "_init_db",
                           "description": "No change: the statement has no repository_id column.",
                           "old_code": block, "new_code": block})

    monkeypatch.setattr(np_, "_plan_part_edit", declines)
    unapplied: list = []
    extra, new, _status = asyncio.run(np_._plan_step_followups(
        None, "m", filename="db.py", symbol_name="_init_db", description="d",
        first_raw=json.dumps({"filename": "db.py", "symbol": "_init_db", "new_code": SPLICE_NEW}),
        content=src, symbol_map=smap, user_request="u", chain_seq=1,
        unapplied=unapplied, arch_model="gpt-5.6-terra", preset_parts=[PART], rounds=1))
    assert extra == [] and new == src and unapplied == [PART]


def test_the_part_prompt_tells_the_editor_not_to_decline_over_a_missing_neighbour(monkeypatch):
    import services.pipeline.natural_pipeline as np_
    lines = _init_db()
    src = "\n".join(lines) + "\n"
    smap = np_.parser.parse(src, "db.py")
    seen = {}

    async def fake(*_a, **kw):
        seen["description"] = kw["description"]
        return None

    monkeypatch.setattr(np_, "_plan_part_edit", fake)
    asyncio.run(np_._plan_step_followups(
        None, "m", filename="db.py", symbol_name="_init_db", description="d", first_raw="{}",
        content=src, symbol_map=smap, user_request="u", chain_seq=1, unapplied=[],
        arch_model="gpt-5.6-terra", preset_parts=[PART], rounds=1))
    assert "do not decline" in seen["description"] and "Do ONLY this part." in seen["description"]
