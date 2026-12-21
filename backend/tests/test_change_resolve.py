"""Step 4: only a mechanical proof closes a change; the model's claim counts for nothing."""
import json
import uuid

from database import get_db_ctx
from services import change_resolve as cres
from services import change_resolutions as cr
from tests.test_change_ledger import _applied, _card, _change
from tests.test_plan_build_qa_branch import plan_db  # noqa: F401

PATH = "backend/services/chat_titles.py"
REGION_NEW = "def title_from_prompt(p):\n    return p\n\n\ndef name_session_from_prompt(conn, sid, prompt):\n    return 'x'\n"
INNER_NEW = "def name_session_from_prompt(conn, sid, prompt):\n    return 'x'"


def _span(change, start, end, new_code):
    change["symbol"].update(start_line=start, end_line=end)
    change["new_code"] = new_code
    return change


def _file(sid, text):
    with get_db_ctx() as conn:
        conn.execute("INSERT INTO session_files (id, session_id, filename, content, language) VALUES (?,?,?,?,?)",
                     (str(uuid.uuid4()), sid, PATH, text, "python"))
        conn.commit()


def _flagged(cid="dupdupdup", **kw):
    ch = _change(cid, "maybe_title_chat", "blocked", 4, ["llm"], "CHAT_USER_COLUMN is not defined")
    return _span(ch, kw.get("start", 121), kw.get("end", 148), kw.get("new", INNER_NEW))


def test_a_change_inside_an_applied_sibling_is_superseded(plan_db):
    sid = plan_db["sid"]
    _card(sid, [_span(_change("regionaaaa", "_text_region_L88_148"), 88, 148, REGION_NEW), _flagged()], PATH)
    _applied(sid, "regionaaaa")
    out = cres.resolve_change(sid, "dupdupdup", by="agent")
    assert out["ok"] and out["state"] == "superseded" and out["changed"]
    assert cr.list_resolved(sid) == [{"id": "dupdupdup", "state": "superseded", "by": "agent", "reason": out["reason"]}]


def test_a_change_whose_code_is_already_in_the_file_is_closed(plan_db):
    sid = plan_db["sid"]
    _card(sid, [_flagged(start=0, end=0)], PATH)
    _file(sid, "x = 1\n\n" + INNER_NEW + "\n")
    out = cres.resolve_change(sid, "dupdupdup")
    assert out["ok"] and out["state"] == "already_applied"


def test_refusals_never_write(plan_db):
    sid = plan_db["sid"]
    machine = _change("tscblocked", "f", "blocked", 2, ["tsc"], "type error")
    _span(machine, 10, 12, "def f(): pass")
    _card(sid, [machine, _flagged()], PATH)
    _file(sid, "nothing relevant here\n")
    assert not cres.resolve_change(sid, "tscblocked")["ok"]  # machine-verified
    assert not cres.resolve_change(sid, "dupdupdup")["ok"]   # code is nowhere
    assert not cres.resolve_change(sid, "no-such-id")["ok"]
    assert not cres.resolve_change(sid, "")["ok"]
    assert cr.list_resolved(sid) == []


def test_repeat_is_idempotent_and_applied_changes_are_left_alone(plan_db):
    sid = plan_db["sid"]
    _card(sid, [_span(_change("regionaaaa", "r"), 88, 148, REGION_NEW), _flagged()], PATH)
    _applied(sid, "regionaaaa")
    assert cres.resolve_change(sid, "dupdupdup")["changed"]
    again = cres.resolve_change(sid, "dupdupdup")
    assert again["ok"] and again["changed"] is False
    assert cres.resolve_change(sid, "regionaaaa")["changed"] is False


def test_an_id_from_another_session_is_unknown(plan_db):
    sid = plan_db["sid"]
    _card(sid, [_flagged()], PATH)
    assert not cres.resolve_change(str(uuid.uuid4()), "dupdupdup")["ok"]


def test_tool_call_parsing_and_footer(plan_db):
    sid = plan_db["sid"]
    assert cres.parse_body('{"change_id": "abc"}') == {"change_id": "abc"}
    assert cres.parse_body("abc12345") == {"change_id": "abc12345"}
    assert "_invalid" in cres.parse_body("") and "_invalid" in cres.parse_body("{}")
    text, res = cres.run_tool_call(sid, "{}")
    assert res is None and "not valid" in text
    _card(sid, [_span(_change("regionaaaa", "r"), 88, 148, REGION_NEW), _flagged()], PATH)
    _applied(sid, "regionaaaa")
    logs = []
    text, res = cres.run_tool_call(sid, json.dumps({"change_id": "dupdupdup"}), lambda e, **k: logs.append(e))
    assert text.startswith("Closed change dupdupdu") and res["state"] == "superseded" and logs == ["change_resolve_accepted"]
