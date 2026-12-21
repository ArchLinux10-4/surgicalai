"""Replay of the 135-185 log: a step whose code already exists closes without a write."""
import asyncio
import json

from services.plan_step_outcome import UNVERIFIED_NOOP_MARK
from tests.loop_harness import _run, _text_events
from tests.test_plan_build_qa_branch import plan_db  # noqa: F401

FILE = "frontend/src/components/Wrapper.tsx"
BODY = ["import React from 'react'", "", "export function Wrapper() {", "  return <div className=\"w\" />", "}"]
STEP = [{"filename": FILE, "symbol": "Wrapper", "description": "Add the Wrapper component"}]


def _go(monkeypatch, plan_db, raw):
    logs = []
    _, events = asyncio.run(_run(
        monkeypatch, "Implement the attached implementation_plan steps exactly.",
        [_text_events(f"<surgical_edit>{raw}</surgical_edit>")], logs=logs,
        session_id=plan_db["sid"], user_id="user-a",
        session_files=[{"id": "w", "filename": FILE, "content": "\n".join(BODY), "language": "typescript", "file_type": "code"}],
        forced_edit_plan=STEP, plan_run_id="r1", segment_budget_s=600,
        settings={"plan_step_followup": "false"},
    ))
    result = next(json.loads(e["content"]) for e in events if e["type"] == "smart_result")
    return result, logs, events


def _claim(**ev):
    return json.dumps({"filename": FILE, "symbol": "Wrapper", "already_satisfied": True,
                       "requirements": [{"text": "Wrapper exists", "evidence": ev}]})


def test_verified_claim_is_reported_without_a_write_or_a_skip(monkeypatch, plan_db):
    result, logs, _ = _go(monkeypatch, plan_db, _claim(start_line=3, end_line=5, quote="export function Wrapper() {"))
    assert not result["changes_by_file"] and not result["skipped_changes"]
    row, = result["verified_existing"]
    assert row["symbol"] == "Wrapper" and row["evidence"][0]["start_line"] == 3
    assert row["excerpts"][0]["code"].startswith("export function Wrapper")
    assert any(k == "plan_step_verified_existing" for k, _ in logs)


def test_claim_with_a_missing_wrapper_is_not_satisfied(monkeypatch, plan_db):
    result, _, _ = _go(monkeypatch, plan_db, _claim(start_line=3, end_line=5, quote="export function MissingWrapper() {"))
    assert not result.get("verified_existing")
    skip, = result["skipped_changes"]
    assert UNVERIFIED_NOOP_MARK in skip["reason"].lower()


def test_identity_block_that_proves_nothing_stays_unverified(monkeypatch, plan_db):
    raw = json.dumps({"filename": FILE, "symbol": "Wrapper", "old_code": "no such text here at all",
                      "new_code": "no such text here at all", "description": "No change needed"})
    result, _, _ = _go(monkeypatch, plan_db, raw)
    assert not result.get("verified_existing")
    assert UNVERIFIED_NOOP_MARK in result["skipped_changes"][0]["reason"].lower()
