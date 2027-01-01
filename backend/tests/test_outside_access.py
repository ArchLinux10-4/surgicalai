"""Files on this Mac outside the open folder, and administrator actions.

Everything runs against a temporary HOME and database. Nothing asks for a
password: the helper and osascript are faked.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)
sys.path.insert(0, str(Path(_BACKEND).parent / "scripts"))

import database  # noqa: E402
import local_agent_core as core  # noqa: E402
from services import local_exec, outside_access  # noqa: E402
from services.repo_apply import apply_files, bind_created_file, content_sha  # noqa: E402

SESSION, USER = "sess-outside", "user-outside"


@pytest.fixture
def home(tmp_path, monkeypatch):
    base = Path(os.path.realpath(tmp_path))
    home = base / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SURGICALAI_BACKUP_DIR", str(base / "helper-backups"))
    monkeypatch.setattr(database, "USE_POSTGRES", False)
    monkeypatch.setattr(database, "DB_DIR", base / "state")
    monkeypatch.setattr(database, "DB_PATH", base / "state" / "surgicalai.db")
    monkeypatch.setattr(outside_access, "_on_mac", lambda: True)
    monkeypatch.setattr(local_exec, "local_agent_enabled", lambda: True)
    database.init_db()
    with database.get_db_ctx() as conn:
        conn.execute("INSERT INTO users (id, username, hashed_password) VALUES (?, ?, ?)",
                     (USER, "outside", "x"))
        conn.execute("INSERT INTO chat_sessions (id, user_id, title) VALUES (?, ?, ?)",
                     (SESSION, USER, "t"))
        conn.commit()
    return home


def _inbox(*actions):
    queue: asyncio.Queue = asyncio.Queue()

    def reply():
        for action in actions:
            queue.put_nowait({"type": "local_cli_response", "action": action})
    return queue, reply


def _drive(generator, inbox_reply=None):
    """Run an async generator, answering each approval card."""
    async def run():
        events = []
        async for event in generator:
            events.append(event)
            if event.get("type") == "local_approval_needed" and inbox_reply:
                # After the wait starts: it drops replies that arrived before it.
                asyncio.get_running_loop().call_later(0.05, inbox_reply)
        return events
    return asyncio.run(run())


def _stage(edit_blocks, action="approve", new_blocks=(), root=""):
    queue, reply = _inbox(action)
    events = _drive(outside_access.stage_targets(
        SESSION, USER, list(edit_blocks), list(new_blocks), [], root, queue, timeout=5), reply)
    return events[:-1], events[-1]


def _block(name):
    return json.dumps({"filename": name, "symbol": name, "new_code": "export A=2\n"})


def _grant(path):
    outside_access.add_grant(SESSION, USER, str(path), "file")


def test_edit_of_a_file_that_was_never_attached_asks_then_stages(home):
    profile = home / ".bash_profile"
    profile.write_text("export A=1\n")
    cards, done = _stage([_block("~/.bash_profile")])
    assert [c["level"] for c in cards] == ["access"]
    assert cards[0]["allow_always"] is False
    assert done["skipped"] == []
    assert [s["filename"] for s in done["staged"]] == ["~/.bash_profile"]
    assert json.loads(done["edit_blocks"][0])["filename"] == "~/.bash_profile"
    assert profile.read_text() == "export A=1\n"


def test_bare_home_name_without_a_folder(home):
    (home / ".bash_profile").write_text("x\n")
    _cards, done = _stage([_block(".bash_profile")])
    assert [s["filename"] for s in done["staged"]] == ["~/.bash_profile"]


def test_rejected_access_is_reported(home):
    (home / ".zshrc").write_text("x\n")
    _cards, done = _stage([_block("~/.zshrc")], action="reject")
    assert done["edit_blocks"] == [] and done["staged"] == []
    assert "rejected" in done["skipped"][0]["reason"].lower()


def test_approval_lasts_for_the_chat_only(home):
    folder = home / "tools"
    folder.mkdir()
    (folder / "a.conf").write_text("a\n")
    (folder / "b.conf").write_text("b\n")
    _stage([_block("~/tools/a.conf")])
    cards, done = _stage([_block("~/tools/b.conf")])
    assert cards == [] and len(done["staged"]) == 1
    assert not outside_access.covered("another-chat", str(folder / "b.conf"))


def test_broad_folder_approval_covers_only_the_file(home):
    (home / ".zshrc").write_text("x\n")
    (home / ".vimrc").write_text("y\n")
    _stage([_block("~/.zshrc")])
    assert not outside_access.covered(SESSION, str(home / ".vimrc"))


def test_secret_file_is_never_covered_by_a_folder(home):
    folder = home / "tools"
    folder.mkdir()
    (folder / "deploy.pem").write_text("key\n")
    outside_access.add_grant(SESSION, USER, str(folder), "dir")
    assert not outside_access.covered(SESSION, str(folder / "deploy.pem"))
    cards, _done = _stage([_block("~/tools/deploy.pem")])
    assert cards[0]["level"] == "protected"
    assert "model provider" in cards[0]["summary"]


@pytest.mark.parametrize("name", [".SSH/config", ".aws/credentials", "p/.env.local", ".zsh_history"])
def test_secret_names_ignore_case(home, name):
    assert outside_access.is_secret(str(home / name))


def test_own_data_is_refused_even_when_approved(home):
    token = home / ".surgicalai" / "local-agent-token"
    token.parent.mkdir()
    token.write_text("t")
    _grant(token)
    assert not outside_access.covered(SESSION, str(token))
    cards, done = _stage([_block(str(token))])
    assert cards == [] and done["staged"] == []


def test_off_when_hosted(home, monkeypatch):
    monkeypatch.setattr(database, "USE_POSTGRES", True)
    assert not outside_access.enabled() and not outside_access.enabled(force=True)


def test_home_names_are_never_bound_into_a_project(home):
    assert bind_created_file(SESSION, "missing", "~/.zshrc") is None
    assert not (home / "~").exists()


def _edit_chat_copy(file_id, content):
    with database.get_db_ctx() as conn:
        conn.execute("UPDATE session_files SET content = ?, edited = 1 WHERE id = ?", (content, file_id))
        conn.commit()


def test_save_keeps_mode_and_symlink_and_backs_up(home):
    real = home / "dotfiles" / "profile"
    real.parent.mkdir()
    real.write_text("one\n")
    os.chmod(real, 0o644)
    link = home / ".profile"
    link.symlink_to(real)
    _cards, done = _stage([_block("~/.profile")])
    row = done["staged"][0]
    _edit_chat_copy(row["id"], "two\n")
    result = apply_files(SESSION, USER, [row["id"]])
    assert [a["repo_path"] for a in result["applied"]] == [row["filename"]], result
    assert real.read_text() == "two\n" and link.is_symlink()
    assert stat.S_IMODE(real.stat().st_mode) == 0o644
    backups = list((database.DB_DIR / "backups").rglob("*"))
    assert any(b.is_file() and b.read_text() == "one\n" for b in backups)


def test_revoked_approval_stops_the_save(home):
    target = home / ".zshrc"
    target.write_text("one\n")
    _cards, done = _stage([_block("~/.zshrc")])
    _edit_chat_copy(done["staged"][0]["id"], "two\n")
    assert outside_access.revoke(SESSION, str(target))
    result = apply_files(SESSION, USER, [done["staged"][0]["id"]])
    assert result["applied"] == [] and target.read_text() == "one\n"


def test_helper_write_keeps_mode_and_symlink(home):
    real = home / "real"
    real.write_text("one\n")
    os.chmod(real, 0o640)
    link = home / "link"
    link.symlink_to(real)
    assert core.write_file(str(link), "two\n", content_sha("one\n"))["ok"]
    assert link.is_symlink() and real.read_text() == "two\n"
    assert stat.S_IMODE(real.stat().st_mode) == 0o640


# ── sudo and the password prompt ────────────────────────────────────────────

def _calls(monkeypatch):
    seen = []

    def fake(endpoint, payload, timeout=120):
        seen.append((endpoint, payload))
        return {"exit_code": 0, "stdout": "ok", "stderr": "", "status": 200}
    monkeypatch.setattr(local_exec, "_call_helper", fake)
    monkeypatch.setattr(local_exec, "local_available", lambda *a: True)
    monkeypatch.setattr(local_exec, "local_helper_ready", lambda: True)
    return seen


def _resolve(body, action, mode="edit"):
    queue, reply = _inbox(action)
    return _drive(local_exec.resolve_local_call(
        body, mode, 0, queue, user_id=USER, session_id=SESSION, timeout=5), reply)


@pytest.mark.parametrize("action", ["reject", "skip"])
def test_sudo_never_runs_unapproved(home, monkeypatch, action):
    seen = _calls(monkeypatch)
    events = _resolve("action: exec\nsudo ls /var/root", action)
    assert events[0]["level"] == "admin"
    assert events[-1]["run"] is False and seen == []


def test_approved_sudo_goes_to_the_password_endpoint_every_time(home, monkeypatch):
    seen = _calls(monkeypatch)
    for _ in range(2):
        events = _resolve("action: exec\nsudo ls /var/root", "approve")
        assert events[0]["type"] == "local_approval_needed"
    assert [endpoint for endpoint, _ in seen] == ["/admin-exec", "/admin-exec"]
    assert seen[0][1]["argv"] == ["ls", "/var/root"]


def test_sudo_is_not_always_allowed_and_refused_in_ask(home, monkeypatch):
    rules = ["sudo", "sudo ls", "ls"]
    state = local_exec.begin_local_call("action: exec\nsudo ls", "edit", 0, "", rules, True)
    assert state["needs_approval"] and not state["run"]
    state = local_exec.begin_local_call("action: exec\nsudo ls", "ask", 0, "", rules, True)
    assert not state["run"] and not state["needs_approval"]
    assert "error" in local_exec.classify("exec", {"command": "sudo -S ls"}, "", True)


def test_admin_cancel_and_argument_passing(monkeypatch):
    seen = []

    def cancelled(args, timeout):
        seen.append(args)
        return subprocess.CompletedProcess(args, 1, "", "0:9: execution error: User canceled. (-128)\n")
    monkeypatch.setattr(core, "_osascript", cancelled)
    done = core.admin_exec(["ls", "a; rm -rf /"], "/")
    assert done["cancelled"] and done["status"] == 409
    assert seen[0][0] == "/" and seen[0][-1] == "a; rm -rf /"
    assert "a; rm" not in core.ADMIN_SCRIPT


@pytest.mark.skipif(not shutil.which("shasum"), reason="needs shasum")
def test_admin_write_script(tmp_path):
    """The root script, run as the current user against temporary files."""
    new, target = tmp_path / "new", tmp_path / "target"
    new.write_text("after\n")
    target.write_text("before\n")
    os.chmod(target, 0o640)

    def run(expected, want_new="after\n"):
        return subprocess.run(
            ["/bin/sh", "-c", core.ADMIN_WRITE_SCRIPT, "sh", str(new), str(target),
             expected, core.content_sha(want_new), str(tmp_path)]).returncode

    assert run(core.content_sha("stale\n")) == 3
    assert run(core.content_sha("before\n"), "other\n") == 4
    assert run("") == 3
    assert target.read_text() == "before\n"
    assert run(core.content_sha("before\n")) == 0
    assert target.read_text() == "after\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert not list(tmp_path.glob("sai-admin.*"))


def test_admin_write_refuses_system_and_indirect_paths(tmp_path):
    assert core.admin_write("/System/x", "a")["status"] in (400, 403)
    assert core.admin_write("relative", "a")["status"] == 400
    real = Path(os.path.realpath(tmp_path)) / "real"
    real.write_text("x")
    link = real.parent / "link"
    link.symlink_to(real)
    assert core.admin_write(str(link), "a")["status"] == 400


# ── Offline ─────────────────────────────────────────────────────────────────

def test_offline_outside_write_asks_and_stages(home):
    from services.offline import offline_tools
    (home / ".zshrc").write_text("a\n")
    args = {"path": "~/.zshrc", "old_string": "a", "new_string": "b"}
    lookup, files, approved = {}, [], set()
    queue, reply = _inbox("approve")
    events = _drive(offline_tools._stage_offline_target(
        args, session_id=SESSION, user_id=USER, root="", client_inbox=queue,
        file_content_lookup=lookup, session_files=files, approved=approved), reply)
    assert events[-1]["staged"] and not events[-1]["error"]
    changes: dict = {}
    said = offline_tools._handle_edit_file_call(
        args, mode="edit", file_content_lookup=lookup, session_files=files,
        repo_root="", changes_by_file=changes)
    assert "Recorded edit" in said and list(changes) == ["~/.zshrc"]
    assert (home / ".zshrc").read_text() == "a\n"


def test_offline_write_still_refuses_unapproved_outside_paths(home):
    from services.offline import offline_tools
    said = offline_tools._handle_write_file_call(
        {"path": "~/.zshrc", "content": "x"}, mode="edit", file_content_lookup={},
        session_files=[], session_names=set(), repo_root="", new_file_proposals=[],
        changes_by_file={})
    assert "relative path" in said


def test_offline_approved_command_runs_normally_and_reads_stay_sandboxed(home, tmp_path, monkeypatch):
    from services.offline import offline_sandbox
    seen = _calls(monkeypatch)
    monkeypatch.setattr(offline_sandbox, "helper_ready", lambda: True)
    monkeypatch.setattr(offline_sandbox, "protected_dirs", lambda: [])
    project = home / "project"
    project.mkdir()

    def offline(body):
        queue, reply = _inbox("approve")
        return _drive(local_exec.resolve_local_call(
            body, "edit", 0, queue, session_id=SESSION, user_id=USER, root=str(project),
            timeout=5, force_enabled=True, offline=True), reply)

    offline("action: exec\nnpm install left-pad")
    assert seen[-1][0] == "/exec"
    offline("action: exec\nls")
    assert seen[-1][0] == "/exec-sandboxed" and seen[-1][1]["writable"] is False


@pytest.mark.parametrize("command", ["ls", "cat notes.txt", "rg password Documents"])
def test_every_command_asks_when_no_folder_is_open(home, command):
    state = local_exec.begin_local_call("action: exec\n" + command, "edit", 0, "", [], True)
    assert state["needs_approval"] and not state["run"]


def test_mac_prompt_text_explains_sudo(home):
    from services.agent_tool_spec import local_text
    text = local_text("tag")
    assert "write sudo then the command" in text and "No sudo" not in text


def test_root_owned_save_goes_through_the_password_helper(home, monkeypatch):
    target = home / "hosts"
    target.write_text("one\n")
    _cards, done = _stage([_block("~/hosts")])
    _edit_chat_copy(done["staged"][0]["id"], "two\n")
    seen = []

    def cancelled(endpoint, payload, timeout=120):
        seen.append((endpoint, payload))
        return {"cancelled": True, "error": "cancelled", "status": 409}
    monkeypatch.setattr(outside_access, "needs_admin", lambda _path: True)
    monkeypatch.setattr(local_exec, "_call_helper", cancelled)
    result = apply_files(SESSION, USER, [done["staged"][0]["id"]])
    assert result["applied"] == [] and target.read_text() == "one\n"
    assert seen[0][0] == "/admin-write" and seen[0][1]["expected_sha"] == content_sha("one\n")


@pytest.mark.parametrize("answer", ["approve", "reject"])
def test_whole_reply_editing_an_unattached_home_file(home, monkeypatch, answer):
    """The original bug: the edit was dropped as file_not_in_session and nothing asked."""
    import loop_harness as h
    from services import pipeline

    profile = home / ".bash_profile"
    profile.write_text("export PATH=/usr/bin\n")
    block = json.dumps({
        "filename": "~/.bash_profile", "symbol": ".bash_profile", "description": "add bin",
        "old_code": "export PATH=/usr/bin", "new_code": "export PATH=/usr/bin:$HOME/bin",
    })
    h._install(monkeypatch, [h._text_events(f"Adding it.\n<surgical_edit>{block}</surgical_edit>")],
               settings={"qa_enabled": "false", "qa_agent_enabled": "false"})
    queue, reply = _inbox(answer)

    async def run():
        events = []
        async for chunk in pipeline.run_natural_pipeline_stream(
                [], "add ~/bin to my PATH", [], session_id=SESSION, user_id=USER,
                client_inbox=queue):
            events += await h._collect(_one(chunk))
            if events[-1].get("type") == "local_approval_needed":
                asyncio.get_running_loop().call_later(0.05, reply)
        return events

    events = asyncio.run(run())
    assert [e["level"] for e in events if e.get("type") == "local_approval_needed"] == ["access"]
    result = json.loads([e for e in events if e.get("type") == "smart_result"][-1]["content"])
    if answer == "approve":
        assert list(result["changes_by_file"]) == ["~/.bash_profile"], result
    else:
        assert not result["changes_by_file"]
        assert "rejected" in result["skipped_changes"][0]["reason"].lower()
    assert profile.read_text() == "export PATH=/usr/bin\n"


async def _one(chunk):
    yield chunk


def _upload(monkeypatch, name, content):
    from routers import session_files
    monkeypatch.setattr(session_files, "require_session_access_from_request", lambda *a: USER)
    return session_files.upload_session_file(
        SESSION, {"filename": name, "content": content, "origin": "created"}, None)


def test_new_outside_file_is_saved_only_after_review(home, monkeypatch):
    cards, done = _stage([], new_blocks=[json.dumps({"filename": "~/.inputrc", "content": "set x\n"})])
    assert len(cards) == 1 and done["new_file_blocks"]
    row = _upload(monkeypatch, "~/.inputrc", "set x\n")
    assert not (home / ".inputrc").exists()
    result = apply_files(SESSION, USER, [row["id"]])
    assert result["applied"], result
    assert (home / ".inputrc").read_text() == "set x\n" and not (home / "~").exists()


def test_undo_puts_a_saved_outside_file_back(home, monkeypatch):
    from routers import session_files
    monkeypatch.setattr(session_files, "require_session_access_from_request", lambda *a: USER)
    target = home / ".zshrc"
    target.write_text("one\n")
    _cards, done = _stage([_block("~/.zshrc")])
    file_id = done["staged"][0]["id"]
    session_files.update_session_file(
        SESSION, file_id, {"content": "two\n", "expected_sha": content_sha("one\n")}, None)
    assert apply_files(SESSION, USER, [file_id])["applied"]
    assert target.read_text() == "two\n"
    session_files.undo_session_file(SESSION, file_id, None)
    assert target.read_text() == "one\n"
