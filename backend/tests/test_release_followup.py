"""A release request is not finished when the model describes the next step.

Evidence: session d5576e72 (2026-12-18). After the version bump was applied the
user asked a status question, the loop classified it as a plain question, the
model answered "Next is to commit the bump, open the PR, and merge", and the
turn ended. Every git result also told the model to "Report this result".
"""
import asyncio

import pytest

from tests.loop_harness import _run, _text_events, _user_text, tool_turn

_HISTORY_NOTE = "bump the mac version, open a PR and merge it"


def _enable_git(monkeypatch, notes):
    monkeypatch.setattr("services.repo_tools.session_repo",
                        lambda sid: {"name": "surgicalai", "root_path": "/tmp/x", "user_id": "u"})
    monkeypatch.setattr("services.git_cli.git_agent_tools_enabled", lambda: True)
    queue = list(notes)

    async def _fake(*a, **k):
        yield {"type": "git_done", "note": queue.pop(0) if queue else "ok", "run": True, "ok": True,
               "out": {"exit_code": 0}}

    monkeypatch.setattr("services.git_cli.resolve_git_call", _fake)


def _git(text, cmd="git status --short --branch"):
    return tool_turn(text, "<git_cli>", cmd, "</git_cli>")


async def _go(monkeypatch, request, rounds, history, logs=None, notes=("clean",)):
    from tests import loop_harness as h
    _enable_git(monkeypatch, notes)
    client = h._install(monkeypatch, rounds, logs=logs)
    from services import pipeline
    events = await h._collect(pipeline.run_natural_pipeline_stream(
        session_files=[], user_request=request, conversation_history=history,
        session_id="", user_id="u", is_agent_task=False))
    assert events[-1]["type"] == "done", events[-1]
    return client, events


def _hist(*pairs):
    return [{"role": r, "content": c} for r, c in pairs]


def test_status_question_in_a_release_does_not_end_on_announced_next_step(monkeypatch):
    logs = []
    history = _hist(("user", _HISTORY_NOTE), ("assistant", "Edits ready. Apply them."))
    client, events = asyncio.run(_go(
        monkeypatch, "did it deploy?",
        [_git("Checking. "),
         _text_events("No. Next is to commit the bump, open the PR, and merge it."),
         _git("Committing now. ", "git publish --branch b --message m --title t --body b"),
         _text_events("PR opened and merged. Run the publish script yourself.")],
        history, logs=logs, notes=("clean", "published")))
    assert len(client.messages.calls) == 4
    assert "Report this result" not in _user_text(client.messages.calls[1])
    assert any(n == "agent_loop_release_nudge" for n, _ in logs)


def test_go_ahead_is_not_told_to_report_after_each_git_result(monkeypatch):
    history = _hist(("user", _HISTORY_NOTE), ("assistant", "Edits ready."))
    client, _ = asyncio.run(_go(
        monkeypatch, "ok",
        [_git("Checking. "), _text_events("All done and verified.")], history))
    assert "Report this result" not in _user_text(client.messages.calls[1])


def test_a_finished_release_answer_is_not_nudged(monkeypatch):
    logs = []
    history = _hist(("user", _HISTORY_NOTE), ("assistant", "ok"))
    client, _ = asyncio.run(_go(
        monkeypatch, "did it deploy?",
        [_git("Checking. "), _text_events("Yes. PR 7 is merged and main is at 0.1.119.")],
        history, logs=logs))
    assert len(client.messages.calls) == 2
    assert not any(n == "agent_loop_release_nudge" for n, _ in logs)
    assert any(n == "agent_loop_release_answer_exit" for n, _ in logs)


def test_handing_the_user_their_own_step_is_not_nudged(monkeypatch):
    logs = []
    history = _hist(("user", _HISTORY_NOTE), ("assistant", "ok"))
    client, _ = asyncio.run(_go(
        monkeypatch, "ok",
        [_git("Checking. "),
         _text_events("Merged. Next you run ./scripts/publish-mac-release.sh yourself.")],
        history, logs=logs))
    assert len(client.messages.calls) == 2
    assert not any(n == "agent_loop_release_nudge" for n, _ in logs)


def test_the_nudge_happens_once(monkeypatch):
    logs = []
    history = _hist(("user", _HISTORY_NOTE), ("assistant", "ok"))
    client, _ = asyncio.run(_go(
        monkeypatch, "ok",
        [_text_events("Next is to open the PR."),
         _text_events("Next is to open the PR.")],
        history, logs=logs))
    assert len(client.messages.calls) == 2
    assert sum(n == "agent_loop_release_nudge" for n, _ in logs) == 1


def test_a_code_question_in_a_release_is_unchanged(monkeypatch):
    logs = []
    history = _hist(("user", _HISTORY_NOTE), ("assistant", "ok"))
    client, _ = asyncio.run(_go(
        monkeypatch, "what does the Sidebar component do?",
        [_text_events("Next is to open the file. It renders the chat list.")],
        history, logs=logs))
    assert len(client.messages.calls) == 1
    assert not any(n.startswith("release_followup") for n, _ in logs)


def test_without_a_release_request_nothing_changes(monkeypatch):
    logs = []
    client, _ = asyncio.run(_go(
        monkeypatch, "ok",
        [_git("Checking. "), _text_events("Next is to commit.")],
        _hist(("user", "rename the sidebar title"), ("assistant", "done")), logs=logs))
    assert "Report this result" in _user_text(client.messages.calls[1])
    assert not any(n.startswith("release_followup") for n, _ in logs)


def test_without_git_tools_nothing_changes(monkeypatch):
    logs = []

    async def _body():
        from tests import loop_harness as h
        from services import pipeline
        monkeypatch.setattr("services.repo_tools.session_repo", lambda sid: None)
        client = h._install(monkeypatch, [_text_events("Next is to merge.")], logs=logs)
        await h._collect(pipeline.run_natural_pipeline_stream(
            session_files=[], user_request="did it deploy?",
            conversation_history=_hist(("user", _HISTORY_NOTE)), session_id="", user_id="u"))
        return client

    client = asyncio.run(_body())
    assert len(client.messages.calls) >= 1
    assert not any(n.startswith("release_followup") for n, _ in logs)


@pytest.mark.parametrize("msg,expected", [
    ("ok", True), ("continue", True), ("proceed", True), ("keep going", True),
    ("you stopped", True), ("did it deploy?", True), ("is it merged?", True),
    ("why is it not deployed yet", True), ("status?", True),
    ("what does the Sidebar component do?", False), ("change the button color", False),
    ("don't merge it", False), ("", False), ("why does the add button fail?", False),
])
def test_release_followup_classifier(msg, expected):
    from services.edit_intent import release_followup
    history = _hist(("user", _HISTORY_NOTE), ("assistant", "ok"))
    assert release_followup(msg, history, git_tools=True) is expected
    assert release_followup(msg, history, git_tools=False) is False


def test_old_release_words_age_out_after_three_user_messages():
    from services.edit_intent import release_followup
    history = _hist(("user", _HISTORY_NOTE), ("user", "a"), ("user", "b"), ("user", "c"))
    assert release_followup("ok", history, git_tools=True) is False


def test_the_current_message_in_history_is_not_its_own_context():
    from services.edit_intent import release_followup
    assert release_followup("ok", _hist(("user", "ok")), git_tools=True) is False
    assert release_followup("ok", _hist(("user", "merge the pull request"), ("user", "ok")),
                            git_tools=True) is True


def test_unfinished_step_detector():
    from services.edit_intent import announces_unfinished_step as f
    assert f("No. Next is to commit the bump, open the PR, and merge it.")
    assert f("I'll now push the branch.")
    assert not f("Merged. Run ./scripts/publish-mac-release.sh yourself.")
    assert not f("All verified.")
    assert not f("")


def test_code_question_about_release_code_is_not_a_release_followup():
    from services.edit_intent import release_followup
    hist = [{"role": "user", "content": "bump the mac version, open a PR and merge it"},
            {"role": "assistant", "content": "Edits ready. Apply them, then I will publish and merge."}]
    for q in ("what does the release_followup function in edit_intent.py do?",
              "explain how the merge logic works",
              "how does `git publish` verify the PR?"):
        assert not release_followup(q, hist, git_tools=True), q


def test_whats_next_continues_a_release():
    from services.edit_intent import release_followup
    hist = [{"role": "user", "content": "bump the mac version, open a PR and merge it"},
            {"role": "assistant", "content": "Edits ready. Apply them, then I will publish and merge."}]
    assert release_followup("what's next?", hist, git_tools=True)
