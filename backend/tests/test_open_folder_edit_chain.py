"""A file that lives only in the open folder must be editable.

Seen live (session e0d6eb8f, gpt-6.2-sol): "Add QABadge / ConfidenceBadge /
FileChangeCard" to ``frontend/src/components/InlineDiffCard.tsx``. The file was
in the open folder, not in the chat. The agent

1. called request_file (chat files only), so the pipeline paused to ask the user
   for a file that was already on disk, and told the agent the user skipped it;
2. then read it with request_repo, which loaded the text but built NO symbol map;
3. so every edit to it was dropped as ``file_not_parseable``, and the card said
   "The edit pointed at the whole file instead of a line next to where it goes".

Real ``run_natural_pipeline_stream`` on the real ``InlineDiffCard.tsx``; only the
model is scripted.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from loop_harness import _OAIChunk, _OAIDelta, _TCDelta, _run
from test_qa_heal_gpt_only import GptClient

REPO_ROOT = Path(__file__).resolve().parents[2]
REL = "frontend/src/components/InlineDiffCard.tsx"
REAL = (REPO_ROOT / REL).read_text(encoding="utf-8")
SIGNATURE = next(ln for ln in REAL.splitlines() if ln.startswith("function FileChangeCard("))
REQUEST = "Add a one-line comment above FileChangeCard in InlineDiffCard.tsx."


def _tool_round(name, **args):
    return [
        _OAIChunk(_OAIDelta(tool_calls=[_TCDelta(
            0, id="call_" + name, name=name, arguments=json.dumps(args),
        )])),
        _OAIChunk(_OAIDelta(), finish_reason="tool_calls"),
    ]


def _edit_round():
    return _tool_round(
        "write_surgical_edit", filename=REL, symbol="FileChangeCard",
        description="Comment above FileChangeCard",
        old_code=SIGNATURE,
        new_code="// Renders one file's change.\n" + SIGNATURE,
    )


@pytest.fixture()
def open_folder(monkeypatch, tmp_path):
    """A session whose only source of InlineDiffCard.tsx is the open folder."""
    folder = tmp_path / "proj"
    (folder / "frontend/src/components").mkdir(parents=True)
    (folder / REL).write_text(REAL, encoding="utf-8")
    (folder / "frontend/src/other").mkdir()
    (folder / "frontend/src/other/Twin.tsx").write_text("export const a = 1\n", encoding="utf-8")
    (folder / "frontend/src/components/Twin.tsx").write_text("export const b = 2\n", encoding="utf-8")
    repo = {"id": "repo-1", "root_path": str(folder), "name": "proj", "user_id": ""}

    def _stage(session_id, user_id, repo_id, rel_path):
        text = (folder / rel_path).read_text(encoding="utf-8")
        return {
            "id": "file-" + hashlib.md5(rel_path.encode()).hexdigest()[:8],
            "filename": rel_path, "content": text, "base_sha": "", "kept_edits": False,
        }

    monkeypatch.setattr("services.repo_tools.session_repo", lambda sid: repo)
    monkeypatch.setattr("services.repo_tools.stage_path", _stage)
    return folder


async def _run_gpt(monkeypatch, rounds):
    logs: list = []
    client = GptClient(rounds, [])
    _client, events = await _run(
        monkeypatch, REQUEST, rounds=[], logs=logs, family="gpt", client=client,
        session_files=[], session_id="sess-1", user_id="user-1",
        settings={"qa_enabled": "0"},
    )
    return client, events, logs


def _names(logs):
    return [n for n, _ in logs]


def _card(events):
    cards = [e for e in events if e.get("type") == "smart_result"]
    assert cards, [e.get("type") for e in events]
    return json.loads(cards[0]["content"])


def _skips(events, logs):
    text = json.dumps(events, default=str) + json.dumps(logs, default=str)
    return "file_not_parseable" in text


@pytest.mark.asyncio
async def test_read_from_open_folder_then_edit_is_applied(monkeypatch, open_folder):
    client, events, logs = await _run_gpt(monkeypatch, [
        _tool_round("request_repo", tool="read_repo_file", path=REL),
        _edit_round(),
    ])
    assert not _skips(events, logs), "edit was dropped as file_not_parseable"
    shipped = json.dumps(_card(events))
    assert "Renders one file's change." in shipped
    added = [kw for n, kw in logs if n == "agent_repo_executed"]
    assert REL in added[0]["symbol_maps_added"]


@pytest.mark.asyncio
async def test_control_without_symbol_map_the_same_edit_is_dropped(monkeypatch, open_folder):
    """Same script with the new step disabled: proves this test drives the old bug."""
    monkeypatch.setattr("services.symbol_maps.ensure_symbol_maps", lambda *a, **k: [])
    _client, events, logs = await _run_gpt(monkeypatch, [
        _tool_round("request_repo", tool="read_repo_file", path=REL),
        _edit_round(),
    ])
    assert _skips(events, logs), "control did not reproduce the failure"


@pytest.mark.asyncio
async def test_request_file_loads_from_open_folder_without_asking_the_user(monkeypatch, open_folder):
    client, events, logs = await _run_gpt(monkeypatch, [
        _tool_round("request_file", filenames=["InlineDiffCard.tsx"]),
        _edit_round(),
    ])
    names = _names(logs)
    assert "agent_filereq_pause_ask" not in names
    assert "agent_filereq_marked_not_found" not in names
    assert "agent_filereq_open_folder_loaded" in names
    assert not _skips(events, logs)
    assert "Renders one file's change." in json.dumps(_card(events))


@pytest.mark.asyncio
async def test_control_without_folder_load_request_file_pauses_for_the_user(monkeypatch, open_folder):
    """Same script with the folder load disabled: the old stall comes back."""
    monkeypatch.setattr("services.repo_tools.load_requested_file", lambda *a, **k: "")
    _client, _events, logs = await _run_gpt(monkeypatch, [
        _tool_round("request_file", filenames=["InlineDiffCard.tsx"]),
        _edit_round(),
    ])
    names = _names(logs)
    assert "agent_filereq_open_folder_loaded" not in names
    assert "agent_filereq_marked_not_found" in names, [n for n in names if "filereq" in n]


def test_load_requested_file_exact_basename_ambiguous_and_missing(open_folder):
    from services.repo_tools import load_requested_file

    files, lookup = [], {}
    assert load_requested_file("s", "u", REL, files, lookup) == REL
    assert lookup[REL] == REAL

    files, lookup = [], {}
    assert load_requested_file("s", "u", "InlineDiffCard.tsx", files, lookup) == REL

    files, lookup = [], {}
    assert load_requested_file("s", "u", "Twin.tsx", files, lookup) == "", \
        "two files share the name: must not guess"
    assert files == []

    assert load_requested_file("s", "u", "Nope.tsx", [], {}) == ""


def test_no_open_folder_means_no_load(monkeypatch):
    from services.repo_tools import load_requested_file
    monkeypatch.setattr("services.repo_tools.session_repo", lambda sid: None)
    assert load_requested_file("s", "u", REL, [], {}) == ""


def test_unreadable_file_is_not_blamed_on_the_edit():
    from services.plan_artifact import plain_skip_reason
    msg = plain_skip_reason({"reason": "file_not_parseable", "symbol": "FileChangeCard", "filename": REL})
    assert "pointed at the whole file" not in msg
    assert "fault in the tool" in msg
    assert "pointed at the whole file" in plain_skip_reason({"reason": "symbol_not_found", "symbol": "X", "filename": REL})
