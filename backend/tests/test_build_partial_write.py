"""Regression cases from the 7ece0955 build: one bad file discarded every verified file."""
import asyncio
import json

import pytest

from services import build_supervisor as sup
from services.build_verification import Verification, hold_unverified, isolate_clean_subset
from services.pipeline.plan_window import compiler_context
from services.task_planner import list_tasks
from test_build_apply import _change
from test_agent_build_fixes import env  # noqa: F401
from test_plan_project_gate import project  # noqa: F401


def _proposal(*, panel_field):
    code = "import { poll } from './poll'\nexport const panel = poll({ " + panel_field + ": 1 })"
    return {
        "summary": "Built one file",
        "changes_by_file": {"panel.ts": {"filename": "panel.ts", "changes": [
            _change("c1", "panel", "export const panel = 1", code)]}},
        "new_files": [{"filename": "poll.ts", "language": "ts",
                       "content": "export const poll = (options: {read: number}) => options.read\n"}],
    }


def _events(sid, rid, monkeypatch, segments):
    """Run a build whose segments yield the given smart_result / extra events."""
    calls = []

    async def generate(**kwargs):
        calls.append([s["filename"] for s in kwargs["forced_edit_plan"]])
        assert len(calls[-1]) == 1
        spec = segments[min(len(calls), len(segments)) - 1]
        for event in spec.get("before", []):
            yield "data: " + json.dumps(event)
        if spec.get("result") is not None:
            parsed = json.loads(json.dumps(spec["result"]))
            wanted = set(calls[-1])
            parsed["new_files"] = [f for f in parsed.get("new_files", []) if f["filename"] in wanted]
            if "panel.ts" not in wanted:
                parsed["changes_by_file"] = {}
            yield "data: " + json.dumps({"type": "smart_result", "content": json.dumps(parsed)})

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", generate)

    async def run():
        await sup.start_build(sid, rid, "user-a", user_request="Build plan")
        return [json.loads(c[6:]) async for c in sup.tail(rid, 0)]

    return calls, asyncio.run(run())


def test_bad_file_does_not_discard_the_clean_file(project, monkeypatch):
    folder, sid, rid = project
    calls, events = _events(sid, rid, monkeypatch, [{"result": _proposal(panel_field="readProjects")}])
    # Segment 1 wrote the file that compiles; the consumer the compiler named stays unwritten.
    assert (folder / "poll.ts").read_text() == "export const poll = (options: {read: number}) => options.read\n"
    assert (folder / "panel.ts").read_text() == "export const panel = 1\n"
    assert calls == [["poll.ts"]] + [["panel.ts"]] * sup.MAX_ATTEMPTS
    by_file = {t["filename"]: t["status"] for t in list_tasks(sid, rid)}
    assert by_file == {"poll.ts": "done", "panel.ts": "blocked"}
    from database import get_db_ctx
    with get_db_ctx() as db:
        saved = " ".join(json.loads(r["content"].removeprefix('__NATURAL_AND_RESULT__:'))['text']
                         for r in db.execute(
                             "SELECT content FROM chat_messages WHERE session_id = ? AND role = 'assistant'", (sid,))
                         if r['content'].startswith('__NATURAL_AND_RESULT__:'))
    assert saved.count("**Verified write** · poll.ts · disk") == 1
    assert "**Verified write** · panel.ts" not in saved
    assert saved.count("**Build verification**") == sup.MAX_ATTEMPTS
    assert "Not written: project verification found 1 new error(s)" in saved
    assert "TS2353" in saved and "panel.ts" in saved and "readProjects" in saved
    assert not next(e for e in events if e['type'] == 'plan_coverage')['coverage']['ok']


def test_credit_pause_keeps_what_was_already_verified_and_written(project, monkeypatch):
    folder, sid, rid = project
    pause = {"type": "credit_paused", "content": {"pause_id": "p1"}}
    calls, events = _events(sid, rid, monkeypatch, [
        {"result": _proposal(panel_field="readProjects")},
        {"before": [pause], "result": _proposal(panel_field="read")},
    ])
    assert calls == [["poll.ts"], ["panel.ts"]]
    # The credit pause in segment 2 cannot take segment 1's verified write back.
    assert (folder / "poll.ts").exists()
    assert (folder / "panel.ts").read_text() == "export const panel = 1\n"
    assert any(e.get("type") == "build_paused" for e in events)
    assert [t['status'] for t in list_tasks(sid, rid)] == ['done', 'pending']
    assert len([e for e in events if e['type'] == 'plan_step_result']) == 1


def _check(errors, candidates=None):
    return Verification(identity=("r",), candidates=candidates or {}, errors=errors)


def _parsed(*names):
    return {"changes_by_file": {n: {"filename": n, "changes": [_change(n, n, "a", "b")]} for n in names},
            "new_files": []}


STEPS = [{"filename": n, "symbol": n} for n in ("a.ts", "b.ts", "c.ts")]


def test_isolate_keeps_files_the_compiler_did_not_name(monkeypatch):
    parsed = _parsed("a.ts", "b.ts", "c.ts")
    monkeypatch.setattr("services.build_verification.verify_segment",
                        lambda sid, p: _check([], {k: "x" for k in p["changes_by_file"]}))
    check, held = isolate_clean_subset(
        "s", parsed, STEPS, _check(["b.ts:3:1 TS2304 Cannot find name"], {"a.ts": "1", "b.ts": "l1\nl2\nbad", "c.ts": "3"}))
    assert sorted(parsed["changes_by_file"]) == ["a.ts", "c.ts"]
    assert not check.errors and sorted(held) == ["b.ts"]
    assert any(s["filename"] == "b.ts" and "TS2304" in s["reason"] for s in parsed["skipped_changes"])
    assert check.rejected_lines("a.ts") == "" and "3: bad" in check.rejected_lines("b.ts")


def test_isolate_follows_a_dependency_chain_then_stops(monkeypatch):
    parsed = _parsed("a.ts", "b.ts", "c.ts")
    rounds = iter([["b.ts:1:1 TS2307 Cannot find module './c'"], []])
    monkeypatch.setattr("services.build_verification.verify_segment",
                        lambda sid, p: _check(next(rounds), {k: "x" for k in p["changes_by_file"]}))
    check, held = isolate_clean_subset("s", parsed, STEPS, _check(["c.ts:1:1 TS2322 bad"]))
    assert sorted(held) == ["b.ts", "c.ts"] and sorted(parsed["changes_by_file"]) == ["a.ts"]
    assert not check.errors


@pytest.mark.parametrize("errors", [
    ["a.ts:1:1 e", "b.ts:1:1 e", "c.ts:1:1 e"],      # every file failed
    ["elsewhere.ts:1:1 e"],                          # a consumer outside the proposal broke
    ["TypeScript: global error"],                    # no owning file
])
def test_isolate_leaves_unattributable_failures_for_whole_proposal_hold(errors, monkeypatch):
    monkeypatch.setattr("services.build_verification.verify_segment",
                        lambda *a: pytest.fail("must not re-verify"))
    parsed = _parsed("a.ts", "b.ts", "c.ts")
    check, held = isolate_clean_subset("s", parsed, STEPS, _check(errors))
    assert held == {} and sorted(parsed["changes_by_file"]) == ["a.ts", "b.ts", "c.ts"]
    hold_unverified(parsed, STEPS, check)
    assert parsed["changes_by_file"] == {}


def test_isolate_never_writes_a_subset_that_does_not_verify(monkeypatch):
    parsed = _parsed("a.ts", "b.ts", "c.ts")
    monkeypatch.setattr("services.build_verification.verify_segment",
                        lambda sid, p: _check(["a.ts:1:1 still broken"], {}))
    check, held = isolate_clean_subset("s", parsed, STEPS, _check(["b.ts:1:1 e"]))
    assert check.errors                      # the caller withholds the whole proposal
    hold_unverified(parsed, STEPS, check)
    assert parsed["changes_by_file"] == {}


def test_isolate_does_not_treat_a_missing_compiler_as_clean(monkeypatch):
    parsed = _parsed("a.ts", "b.ts")
    monkeypatch.setattr("services.build_verification.verify_segment",
                        lambda sid, p: Verification(unavailable="Compiler missing"))
    check, _ = isolate_clean_subset("s", parsed, STEPS, _check(["b.ts:1:1 e"]))
    assert check.unavailable
    hold_unverified(parsed, STEPS, check)
    assert parsed["changes_by_file"] == {}


DIAG = "Compiler diagnostics:\nroutes/chat.py:1992:5 Missing local module\nUse the helper"


def test_diagnostics_elsewhere_do_not_hide_the_steps_own_symbol():
    lines = [f"line {i}" for i in range(1, 2500)]
    # create_session is L303-327. The error is in smart_stream far below it.
    assert compiler_context("routes/chat.py", DIAG, lines, within=(303, 327)) == ""
    # Inside its own range the excerpt is still shown, and legacy callers are unchanged.
    assert "1992: line 1992" in compiler_context("routes/chat.py", DIAG, lines, within=(1900, 2100))
    assert "1992: line 1992" in compiler_context("routes/chat.py", DIAG, lines)


def test_incident_shape_missing_helper_holds_the_route_and_keeps_the_schema(tmp_path, monkeypatch):
    """chat_titles.py timed out: the route that imports it is held, the schema change is kept."""
    import test_build_contracts as c
    from services.build_contracts import check_contracts

    for path in (c.HELPER, c.CHAT):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / c.CHAT).write_text("from services.legacy import x\n")
    (tmp_path / c.DB).write_text(c.database())

    def verify(sid, parsed):
        cands = {fn: fd["changes"][0]["new_code"] for fn, fd in parsed["changes_by_file"].items()}
        return Verification(identity=("r",), candidates=cands, errors=check_contracts(str(tmp_path), cands))

    monkeypatch.setattr("services.build_verification.verify_segment", verify)
    parsed = {"changes_by_file": {
        c.CHAT: {"filename": c.CHAT, "changes": [_change("1", "stream", "x", c.ROUTE)]},
        c.DB: {"filename": c.DB, "changes": [_change("2", "_init_sqlite", "x", c.database(alter=c.ALTER))]},
    }, "new_files": []}
    steps = [{"filename": c.CHAT, "symbol": "stream"}, {"filename": c.DB, "symbol": "_init_sqlite"}]
    first = verify("s", parsed)
    assert first.errors and all(e.startswith(c.CHAT) for e in first.errors)
    check, held = isolate_clean_subset("s", parsed, steps, first)
    assert not check.errors and sorted(held) == [c.CHAT]
    assert list(parsed["changes_by_file"]) == [c.DB]
    assert any("Missing local module services.chat_titles" in s["reason"]
               for s in parsed["skipped_changes"] if s["filename"] == c.CHAT)
