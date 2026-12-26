"""What is left to apply or save, and writing only what the user approved.

One state (`services.change_set`) answers for the status bar, the cards and the
agent. These cases cover the lifecycle of a proposal from card to undo.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import uuid

import pytest

import database
from services import change_set as cs
from services import change_tool

PAGE = "function Page() {\n  const title = 'Old'\n  const sub = 'Plain'\n  return title + sub\n}\n"
HERO = "function Hero() {\n  return 'dots'\n}\n"


@pytest.fixture
def chat(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(database, "USE_POSTGRES", False)
    monkeypatch.setattr(database, "DB_DIR", tmp_path / "state", raising=False)
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "changes.db"))
    database.init_db()
    root = tmp_path / "repo"
    root.mkdir()
    (root / "Page.jsx").write_text(PAGE)
    (root / "Hero.jsx").write_text(HERO)
    return Chat(str(uuid.uuid4()), root)


class Chat:
    def __init__(self, sid, root):
        self.sid, self.root, self.clock = sid, root, 0
        from services.repo_apply import content_sha
        with database.get_db_ctx() as conn:
            for column in ("repo_path", "base_sha"):
                try:
                    conn.execute(f"ALTER TABLE session_files ADD COLUMN {column} TEXT")
                except Exception:
                    pass
            try:
                conn.execute("ALTER TABLE chat_sessions ADD COLUMN repository_id TEXT")
            except Exception:
                pass
            conn.execute("INSERT INTO repositories (id, user_id, name, root_path) VALUES ('r', 'u', 'repo', ?)",
                         (str(root),))
            conn.execute("INSERT INTO chat_sessions (id, title, user_id, repository_id) VALUES (?, 't', 'u', 'r')",
                         (sid,))
            for fid, name, text in (("page", "Page.jsx", PAGE), ("hero", "Hero.jsx", HERO)):
                conn.execute(
                    "INSERT INTO session_files (id, session_id, filename, content, repo_path, base_sha) "
                    "VALUES (?, ?, ?, ?, ?, ?)", (fid, sid, name, text, name, content_sha(text)))
            conn.commit()

    def _message(self, role, content):
        self.clock += 1
        mid = f"m{self.clock}"
        with database.get_db_ctx() as conn:
            conn.execute(
                "INSERT INTO chat_messages (id, session_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                (mid, self.sid, role, content, f"2026-01-01 00:{self.clock:02d}:00"))
            conn.commit()

    def ask(self, text):
        self._message("user", text)

    def card(self, *changes):
        groups: dict = {}
        for change in changes:
            name = change.pop("file")
            fid = name.split(".")[0].lower()
            groups.setdefault(name, {"file_id": fid, "filename": name, "changes": []})["changes"].append(change)
        self._message("assistant", "__SURGICAL_RESULT__:" + json.dumps({"changes_by_file": groups}))

    def text(self, fid="page"):
        with database.get_db_ctx() as conn:
            return conn.execute("SELECT content FROM session_files WHERE id = ? AND session_id = ?",
                                (fid, self.sid)).fetchone()["content"]

    def status(self):
        return cs.statuses(self.sid)


def edit(change_id, old_line, new_line, file="Page.jsx", source=PAGE):
    """One whole-function change, as a card stores it."""
    new = source.replace(old_line, new_line)
    name = file.split(".")[0]
    diff = "\n".join(difflib.unified_diff(source.splitlines(), new.splitlines(), lineterm=""))
    return {
        "file": file, "id": change_id, "original_code": source.rstrip("\n"), "new_code": new.rstrip("\n"),
        "diff": diff, "description": change_id,
        "symbol": {"name": name, "full_path": name, "symbol_type": "function", "start_line": 1,
                   "end_line": len(source.splitlines()), "code": source.rstrip("\n"), "signature": f"function {name}()"},
    }


def title(change_id, word):
    return edit(change_id, "'Old'", f"'{word}'")


def hero(change_id, word):
    return edit(change_id, "'dots'", f"'{word}'", file="Hero.jsx", source=HERO)


def test_a_later_request_replaces_an_option_and_what_came_with_it(chat):
    chat.ask("new heading and new hero")
    chat.card(title("a", "Atlas"), hero("h", "globe"))
    chat.ask("actually a different heading")
    chat.card(title("b", "Meridian"))
    assert chat.status() == {"a": "replaced", "h": "not_included", "b": "ready"}

    cs.include(chat.sid, ["h"])
    assert chat.status()["h"] == "ready"
    cs.set_aside(chat.sid, ["h"])
    assert chat.status()["h"] == "removed"
    cs.include(chat.sid, ["a"])
    assert chat.status()["a"] == "ready" and chat.status()["b"] == "replaced"


def test_a_retry_replaces_only_what_it_redoes(chat):
    chat.ask("new heading and new hero")
    chat.card(title("a", "Atlas"), hero("h", "globe"))
    chat.ask("Retry the edit that was not applied:\n- the heading in Page.jsx")
    chat.card(title("b", "Atlas 2"))
    assert chat.status() == {"a": "replaced", "h": "ready", "b": "ready"}


def test_five_rounds_leave_one_thing_to_apply_and_nothing_after_saving(chat):
    """The reported shape: several design rounds, one accepted, then "why is Apply still there?"."""
    chat.ask("make the heading nicer")
    chat.card(title("one", "Nice"))
    chat.ask("try the atlas style")
    chat.card(title("two", "Atlas"), hero("dots", "globe"))
    chat.ask("something went wrong, try again")
    chat.card(title("three", "Atlas again"), hero("dots2", "globe again"))
    chat.ask("no, just the headline")
    chat.card(title("four", "Headline"))
    assert [c["id"] for c in cs.snapshot(chat.sid)["changes"] if c["status"] == "ready"] == ["four"]

    done = cs.apply(chat.sid, ["four"], save_to_folder=True, revision=cs.snapshot(chat.sid)["revision"])
    assert done["ok"] and "'Headline'" in (chat.root / "Page.jsx").read_text()
    after = cs.snapshot(chat.sid)
    assert not [c for c in after["changes"] if c["status"] in cs.APPLICABLE] and not after["unsaved"]
    assert chat.text("hero") == HERO, "a set aside option was written"
    assert cs.refusals(chat.sid, ["three"]), "an older option must not blend back into the file"


def test_state_is_read_from_the_files_not_remembered(chat):
    chat.ask("new heading")
    chat.card(title("a", "Atlas"))
    (chat.root / "Page.jsx").write_text(PAGE.replace("'Old'", "'Atlas'"))
    assert chat.status()["a"] == "in_file", "typed or pulled into the folder by hand"

    (chat.root / "Page.jsx").write_text(PAGE)
    cs.apply(chat.sid, ["a"])
    assert chat.status()["a"] == "applied" and cs.snapshot(chat.sid)["unsaved"][0]["file"] == "Page.jsx"
    with database.get_db_ctx() as conn:  # a version restore leaves the applied record behind
        conn.execute("UPDATE session_files SET content = ? WHERE id = 'page' AND session_id = ?", (PAGE, chat.sid))
        conn.commit()
    assert chat.status()["a"] == "ready"


def test_apply_is_all_or_nothing_and_undo_restores(chat):
    chat.ask("new heading and new hero")
    chat.card(title("a", "Atlas"), hero("h", "globe"))
    with database.get_db_ctx() as conn:
        conn.execute("UPDATE session_files SET content = 'gone\n' WHERE id = 'hero' AND session_id = ?", (chat.sid,))
        conn.commit()
    with pytest.raises(cs.ChangeSetError):
        cs.apply(chat.sid, ["a", "h"])
    assert chat.text() == PAGE, "one file was written although the other failed"

    with pytest.raises(cs.ChangeSetError):
        cs.apply(chat.sid, ["a"], revision="stale")
    receipt = cs.apply(chat.sid, ["a"], save_to_folder=True)["receipt_id"]
    assert cs.undo(chat.sid, receipt)["ok"]
    assert chat.text() == PAGE and (chat.root / "Page.jsx").read_text() == PAGE
    assert chat.status()["a"] == "ready"


def test_save_can_keep_only_the_changes_the_user_picks(chat):
    chat.ask("new heading")
    chat.card(title("a", "Atlas"))
    chat.ask("and also a new subtitle")
    chat.card(edit("s", "'Plain'", "'Fancy'", source=PAGE.replace("'Old'", "'Atlas'")))
    cs.apply(chat.sid, ["a"])
    cs.apply(chat.sid, ["s"])
    cs.save(chat.sid, ["page"], only_ids=["a"])
    saved = (chat.root / "Page.jsx").read_text()
    assert "'Atlas'" in saved and "'Fancy'" not in saved
    assert chat.status() == {"a": "saved", "s": "ready"}


def _agent(chat, body, answer):
    async def run():
        inbox: asyncio.Queue = asyncio.Queue()
        events = []
        stream = change_tool.resolve_changes_call(
            body, session_id=chat.sid, user_id="u", client_inbox=inbox, dlog=lambda *a, **k: None, timeout=5)
        async for event in stream:
            events.append(event)
            if event["type"] == change_tool.APPROVAL_EVENT:
                assert chat.text() == PAGE, "written before the user answered"
                await inbox.put({"type": change_tool.RESPONSE_TYPE, **answer(event["card"])})
        return events
    return asyncio.run(run())


def test_the_agent_writes_only_what_the_user_approves(chat):
    chat.ask("new heading and new hero")
    chat.card(title("a", "Atlas"), hero("h", "globe"))
    body = json.dumps({"action": "apply", "save_to_folder": True})

    rejected = _agent(chat, body, lambda card: {"action": "reject", "ids": []})
    assert not rejected[-1]["ran"] and chat.text() == PAGE

    done = _agent(chat, body, lambda card: {"action": "approve", "ids": ["a"]})
    assert done[-1]["ran"], done[-1]["note"]
    assert "'Atlas'" in (chat.root / "Page.jsx").read_text()
    assert (chat.root / "Hero.jsx").read_text() == HERO and chat.status()["h"] == "ready"


def test_what_the_agent_and_the_user_read(chat):
    from services.change_ledger import ledger_system_block
    from services.edit_intent import is_change_command, message_wants_edit

    assert ledger_system_block(chat.sid, plan_build=False, agent_task=False) == ""
    chat.ask("new heading")
    chat.card(title("a", "Atlas"))
    block = ledger_system_block(chat.sid, plan_build=False, agent_task=False)
    assert "Ready to apply now: 1 change(s)" in block and "changes_request" in block
    assert "changes_request" not in ledger_system_block(chat.sid, plan_build=False, agent_task=False, can_act=False)

    assert is_change_command("i want you to only apply edits and save files to disk that are part of the changes i approved")
    assert not is_change_command("apply the same changes to the footer")
    assert not message_wants_edit("why do I see Apply all? Answer in 3 short sentences.")
