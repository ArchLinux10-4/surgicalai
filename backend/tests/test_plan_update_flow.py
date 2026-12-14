"""Plan mode: the user can see that a plan was reviewed, updated and saved.

Covers the change summary, the saved read-back check, the no-op detection,
the review -> update -> save stage events, the per-message record that
survives a reload, and that every model family is handed the current plan.
"""
from __future__ import annotations

import json

import pytest

from services.plan_artifact import (
    plan_change_summary,
    plan_update_note,
)
from tests.test_plan_questions import (  # noqa: F401  (stream_env is a fixture)
    PLAN_TEXT,
    _assistant_rows,
    _events,
    _run_turn,
    stream_env,
)


def _plan(steps, lead="## Banner plan\nAdd a banner.\n"):
    body = json.dumps({"steps": steps})
    return f"{lead}\n```implementation_plan\n{body}\n```\n"


S1 = {"filename": "app.py", "symbol": "main", "description": "Add banner"}
S2 = {"filename": "ui.py", "symbol": "render", "description": "Render banner"}
S3 = {"filename": "app.py", "symbol": "route", "description": "Add route"}


# ── change summary ────────────────────────────────────────────────────────────

def _tasks(*steps):
    return [{"filename": s["filename"], "symbol": s["symbol"],
             "description": s["description"], "status": "pending"} for s in steps]


def test_summary_added_removed_changed():
    prev = _tasks(S1, S2)
    new = [S1, {**S2, "description": "Render banner with close button"}, S3]
    out = plan_change_summary(prev, new, "a\nb", "a\nb\nc", "Plan", "Plan", 1, 2)
    assert [r["label"] for r in out["added"]] == ["app.py · route"]
    assert out["changed"] and out["changed"][0]["before"] != out["changed"][0]["after"]
    assert not out["removed"]
    assert out["same"] is False
    assert "added" in out["summary"] and "changed" in out["summary"]


def test_summary_removed_and_same():
    out = plan_change_summary(_tasks(S1, S2), [S1], "x", "x", "Plan", "Plan", 1, 2)
    assert [r["label"] for r in out["removed"]] == ["ui.py · render"]
    same = plan_change_summary(_tasks(S1), [S1], "x\ny", "x\ny", "T", "T", 1, 1)
    assert same["same"] is True
    assert same["added"] == same["removed"] == same["changed"] == []


def test_summary_write_up_edit_alone_is_a_change():
    out = plan_change_summary(_tasks(S1), [S1], "x", "x\nnew line", "T", "T", 1, 2)
    assert out["same"] is False
    assert out["doc_added"] == 1
    assert "write-up" in out["summary"]


# ── update note ───────────────────────────────────────────────────────────────

def test_update_note_kinds():
    created = plan_update_note({"type": "plan_ready", "version": 1, "title": "T",
                                "update_kind": "created", "verified": True,
                                "change": {"summary": "3 steps"}})
    assert created["kind"] == "created" and created["verified"] is True
    upd = plan_update_note({"type": "plan_updated", "version": 2, "update_kind": "updated",
                            "change": {"summary": "1 step added"}})
    assert upd["kind"] == "updated" and upd["text"] == "1 step added"
    assert plan_update_note({"type": "plan_unchanged", "reason": "no_changes"})["kind"] == "unchanged"
    assert plan_update_note({"type": "plan_unchanged", "reason": "invalid_json"})["kind"] == "kept"
    assert plan_update_note({"type": "plan_locked"})["kind"] == "locked"
    assert plan_update_note(None, missing=True)["kind"] == "missing"
    assert plan_update_note(None) is None


# ── smart_stream flow ─────────────────────────────────────────────────────────

def _types(body):
    return [e.get("type") for e in _events(body)]


def test_create_then_update_then_noop(stream_env):
    # 1. first plan -> created
    stream_env["replies"]["texts"] = [_plan([S1])]
    ev = _events(_run_turn(stream_env, "make a plan"))
    ready = next(e for e in ev if e["type"] == "plan_ready")
    assert ready["update_kind"] == "created"
    assert ready["verified"] is True
    assert ready["version"] == 1
    assert ready["note"]["kind"] == "created" and ready["note"]["verified"] is True

    # 2. revise -> updated, with what changed, verified against the DB
    stream_env["replies"]["texts"] = [_plan([S1, S2], lead="## Banner plan\nAdd a banner and render it.\n")]
    stream_env["calls"]["chat_stream"] = 0
    body = _run_turn(stream_env, "add a render step")
    ev = _events(body)
    upd = next(e for e in ev if e["type"] == "plan_updated")
    assert upd["update_kind"] == "updated"
    assert upd["verified"] is True
    assert upd["version"] == 2
    assert upd["change"]["previous_version"] == 1
    assert [r["label"] for r in upd["change"]["added"]] == ["ui.py · render"]

    # stages go reviewing -> updating -> saving, all before the result event
    stages = [e["stage"] for e in ev if e["type"] == "plan_status"]
    assert stages == ["reviewing", "updating", "saving"]
    assert [e["type"] for e in ev].index("plan_updated") > [e["type"] for e in ev].index(
        next(e for e in ev if e.get("stage") == "saving")["type"])
    review = next(e for e in ev if e.get("stage") == "reviewing")
    assert review["version"] == 1

    # the saved message records it, so a reload shows the same thing
    meta = json.loads(_assistant_rows(stream_env)[-1]["metadata"])
    assert meta["plan_update"]["kind"] == "updated"
    assert meta["plan_update"]["version"] == 2

    # 3. identical re-send -> unchanged, version and run untouched
    stream_env["calls"]["chat_stream"] = 0
    ev = _events(_run_turn(stream_env, "re-send the plan"))
    assert not [e for e in ev if e["type"] in ("plan_ready", "plan_updated")]
    same = next(e for e in ev if e["type"] == "plan_unchanged")
    assert same["reason"] == "no_changes"
    meta = json.loads(_assistant_rows(stream_env)[-1]["metadata"])
    assert meta["plan_update"]["kind"] == "unchanged"

    from services.plan_artifact import load_session_plan
    assert load_session_plan(stream_env["sid"])["version"] == 2


def test_first_plan_says_drafting_not_updating(stream_env):
    stream_env["replies"]["texts"] = [_plan([S1])]
    ev = _events(_run_turn(stream_env, "make a plan"))
    stages = [e["stage"] for e in ev if e["type"] == "plan_status"]
    assert stages == ["updating", "saving"]  # nothing to review yet
    texts = [e.get("content") for e in ev if e["type"] == "progress"]
    assert "Drafting the plan..." in texts


def test_reload_surfaces_plan_update(stream_env):
    stream_env["replies"]["texts"] = [_plan([S1])]
    _run_turn(stream_env, "make a plan")
    msgs = stream_env["chat"].get_messages(stream_env["sid"], stream_env["req"])
    last = [m for m in msgs if m["role"] == "assistant"][-1]
    assert last["_plan_update"]["kind"] == "created"


def test_reply_without_plan_is_recorded_as_missing(stream_env):
    stream_env["replies"]["texts"] = ["Sure, here is a thought but no plan at all."]
    ev = _events(_run_turn(stream_env, "update the plan"))
    assert any(e["type"] == "plan_missing" for e in ev)
    meta = json.loads(_assistant_rows(stream_env)[-1]["metadata"])
    assert meta["plan_update"]["kind"] == "missing"


# ── every model family sees and edits the plan ────────────────────────────────

@pytest.mark.parametrize("model", [
    "claude-sonnet-4-6", "gpt-5.1", "grok-4.6", "gemini-2.5-pro",
])
def test_every_model_family_is_given_the_current_plan_and_can_update_it(stream_env, monkeypatch, model):
    db = stream_env["db"]
    monkeypatch.setattr(
        db, "get_setting",
        lambda k, d=None: model if k == "architect_model" else (d if d is not None else ""))

    stream_env["replies"]["texts"] = [_plan([S1])]
    _run_turn(stream_env, "make a plan")

    stream_env["replies"]["texts"] = [_plan([S1, S3], lead="## Banner plan\nAdd a banner and a route.\n")]
    stream_env["calls"]["chat_stream"] = 0
    stream_env["calls"]["messages"].clear()
    ev = _events(_run_turn(stream_env, "add a route step"))

    # the model is handed the saved plan text and its step list
    sent = stream_env["calls"]["messages"][0][-1]["content"]
    assert "Add a banner." in sent
    assert "app.py" in sent
    assert "implementation_plan" in sent

    upd = next(e for e in ev if e["type"] == "plan_updated")
    assert upd["verified"] is True
    assert [r["label"] for r in upd["change"]["added"]] == ["app.py · route"]
    from services.plan_artifact import load_session_plan
    assert "and a route" in load_session_plan(stream_env["sid"])["markdown"]
