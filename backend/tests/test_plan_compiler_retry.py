"""Replay bed240bc through Plan Build, including the actual editor prompt."""
import asyncio
import json

from services.pipeline.plan_window import compiler_context
from tests.loop_harness import _run, _text_events
from tests.test_plan_build_qa_branch import plan_db  # noqa: F401


FILE = "frontend/src/components/ChatPanel.tsx"
REFRESH = "api.chat.getSessions().then(setSessions).catch(() => {})"
OLD = f"        if (isFirst) autoRename()\n        else {REFRESH}"
NEW = f"        {REFRESH}"
NOOP = "    repin()\n    const sessionId = await ensureSession()\n    launchFresh(sessionId, payload)"
DIAGNOSTICS = (
    f"Compiler diagnostics:\n{FILE}:2132:13 TS2304: Cannot find name 'isFirst'.\n"
    f"{FILE}:2132:22 TS2304: Cannot find name 'autoRename'.\n"
    f"{FILE}:2646:9 TS2304: Cannot find name 'renameSession'.\n"
    "other.tsx:1200:1 TS2304: Unrelated.\n\nFix naming."
)


def _build(monkeypatch, plan_db, raw):
    lines = [f"    // filler {i}" for i in range(1, 3201)]
    lines[0] = "export async function ChatPanel() {"
    lines[2131:2133] = OLD.splitlines()
    lines[2645] = "        renameSession()"
    lines[2900:2903] = NOOP.splitlines()
    lines[-1] = "}"
    logs = []
    client, events = asyncio.run(_run(
        monkeypatch, "Implement the attached implementation_plan steps exactly.",
        [_text_events(f"<surgical_edit>{raw}</surgical_edit>")],
        logs=logs, session_id=plan_db["sid"], user_id="user-a",
        session_files=[{"id": "panel", "filename": FILE, "content": "\n".join(lines),
                        "language": "typescript", "file_type": "code"}],
        forced_edit_plan=[{"filename": FILE, "symbol": "ChatPanel", "description": DIAGNOSTICS}],
        plan_run_id="retry", settings={"plan_step_followup": "false"},
    ))
    result = next(json.loads(e["content"]) for e in events if e["type"] == "smart_result")
    return client.messages.calls[0]["messages"][0]["content"], result, logs, events


def test_xml_with_embedded_empty_object_and_distant_errors(monkeypatch, plan_db):
    raw = (f"<filename>{FILE}</filename>\n<symbol>ChatPanel</symbol>\n"
           f"<old_code>{OLD}</old_code>\n<new_code>{NEW}</new_code>")
    prompt, result, logs, _ = _build(monkeypatch, plan_db, raw)
    assert DIAGNOSTICS in prompt
    assert prompt.count("2132:         if (isFirst) autoRename()") == 1
    assert "2646:         renameSession()" in prompt
    assert "filler 1200" not in prompt and "filler 2400" not in prompt
    assert "never span omitted lines" in prompt.lower()
    assert any(k == "plan_chain_update" and v["applied"] for k, v in logs)
    change = next(iter(result["changes_by_file"].values()))["changes"][0]
    assert NEW in change["new_code"] and "autoRename()" not in change["new_code"]


def test_identical_edit_is_retryable_before_success(monkeypatch, plan_db):
    raw = json.dumps({"filename": FILE, "symbol": "ChatPanel", "old_code": NOOP,
                      "new_code": NOOP, "description": "NOT APPLIED: deliberate no-op"})
    _, result, logs, events = _build(monkeypatch, plan_db, raw)
    assert not result["changes_by_file"]
    skip, = result["skipped_changes"]
    assert skip["filename"] == FILE and skip["symbol"] == "ChatPanel"
    # An unchanged block is not a QA verdict: it carries its own label, is retried,
    # and is never counted done (nothing confirmed the step was already present).
    from services.plan_artifact import is_retryable_reason, is_unverified_noop_reason
    assert is_unverified_noop_reason(skip["reason"])
    assert not skip["reason"].startswith("QA found the step incomplete")
    assert is_retryable_reason(skip["reason"])
    assert "NOT APPLIED" in skip["reason"]
    assert not any(k in ("plan_execute_success", "plan_chain_update") for k, _ in logs)
    assert not any("✅ ChatPanel complete" in str(e) for e in events)


def test_stale_or_foreign_locations_leave_anchor_selection_alone():
    assert compiler_context(FILE, DIAGNOSTICS, ["x"] * 1400) == ""
    assert compiler_context(FILE, f"{FILE}:2:1 TS2304: x", ["a", "b"]) == ""
