import json

from services.pipeline.plan_window import parse_plan_step_refusal
from services.plan_step_outcome import parse_step_outcome
from services.step_evidence import excerpts_for_review, identity_outcome, verify_existing

SRC = "line one\nimport { a } from './a'\nexport function Wrapper() {\n  return <A/>\n}\nlast"


def _satisfied(**ev):
    return json.dumps({"filename": "w.tsx", "symbol": "Wrapper", "already_satisfied": True,
                       "requirements": [{"text": "wrapper exists", "evidence": ev}]})


def test_already_satisfied_parses_and_is_not_a_refusal():
    raw = _satisfied(start_line=3, end_line=5, quote="export function Wrapper()")
    out = parse_step_outcome(raw)
    assert out["kind"] == "already_satisfied" and out["requirements"][0]["evidence"]["start_line"] == 3
    assert parse_plan_step_refusal(raw) == ""


def test_edits_refusals_and_garbage_are_not_outcomes():
    assert parse_step_outcome('{"filename":"a","old_code":"x","new_code":"y"}') is None
    assert parse_step_outcome('{"description":"No edit applied","new_code":""}') is None
    assert parse_step_outcome("not json") is None and parse_step_outcome(None) is None


def test_questions_outcome_uses_shared_limits():
    raw = json.dumps({"filename": "a", "symbol": "b", "questions": [
        {"question": "Which?", "options": [{"label": "A"}, {"label": "B"}]}]})
    out = parse_step_outcome(raw)
    assert out["kind"] == "questions" and out["questions"][0]["id"] == "q1"
    bad = json.dumps({"questions": [{"question": "Which?", "options": [{"label": "A"}]}]})
    assert parse_step_outcome(bad) is None


def test_verified_when_quote_is_in_the_stated_lines():
    out = parse_step_outcome(_satisfied(start_line=3, end_line=5, quote="export  function\nWrapper()"))
    res = verify_existing(out, "Add Wrapper", SRC)
    assert res["ok"] and res["evidence"][0]["start_line"] == 3
    assert excerpts_for_review(res["evidence"], SRC)[0]["code"].startswith("export function Wrapper")


def test_quote_outside_range_or_missing_is_rejected():
    out = parse_step_outcome(_satisfied(start_line=1, end_line=2, quote="export function Wrapper()"))
    assert not verify_existing(out, "Add Wrapper", SRC)["ok"]
    assert not verify_existing(parse_step_outcome(_satisfied(start_line=3, end_line=5, quote="")), "x", SRC)["ok"]
    assert not verify_existing(parse_step_outcome(_satisfied(start_line=3, end_line=99, quote="export function Wrapper()")), "x", SRC)["ok"]


def test_every_requirement_needs_evidence():
    raw = json.dumps({"filename": "w", "symbol": "s", "already_satisfied": True, "requirements": [
        {"text": "a", "evidence": {"start_line": 3, "end_line": 3, "quote": "export function Wrapper()"}},
        {"text": "b", "evidence": {"start_line": 1, "end_line": 1, "quote": "does not exist anywhere"}}]})
    assert not verify_existing(parse_step_outcome(raw), "x", SRC)["ok"]
    assert not verify_existing({"kind": "already_satisfied", "requirements": []}, "x", SRC)["ok"]


def test_identity_edit_cannot_satisfy_a_multi_part_step():
    ident = identity_outcome({"filename": "w", "symbol": "s", "old_code": "export function Wrapper() {",
                              "new_code": "export function Wrapper() {", "description": "No change: the statement has no repository_id"})
    assert verify_existing(ident, "Add Wrapper", SRC)["ok"]
    multi = "- add Wrapper\n- add repository_id column\n- export both"
    assert not verify_existing(ident, multi, SRC)["ok"]
    missing = dict(ident, requirements=[{"text": "t", "evidence": {"start_line": None, "end_line": None, "quote": "repository_id INTEGER"}}])
    assert not verify_existing(missing, "Add column", SRC)["ok"]
