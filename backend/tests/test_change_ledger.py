"""Step 3: the Edit agent sees the cards on screen; ordinary turns are unchanged."""
import json
import uuid

from database import get_db_ctx
from services import change_ledger as cl
from services import change_resolutions as cr
from tests.test_plan_build_qa_branch import plan_db  # noqa: F401


def _card(sid, changes, path="backend/services/chat_titles.py", at="2026-01-01 10:00:00"):
    result = {"changes_by_file": {path: {"filename": path, "changes": changes}}}
    with get_db_ctx() as conn:
        conn.execute("INSERT INTO chat_messages (id, session_id, role, content, created_at) VALUES (?,?,?,?,?)",
                     (str(uuid.uuid4()), sid, "assistant", "__NATURAL_AND_RESULT__:" + json.dumps({"text": "", "result": result}), at))
        conn.commit()


def _change(cid, name, verdict="safe", score=9, sources=(), summary=""):
    return {"id": cid, "diff": "-a\n+b", "symbol": {"name": name},
            "qa_result": {"verdict": verdict, "qa_score": score, "block_sources": list(sources), "summary": summary}}


def _applied(sid, *ids):
    with get_db_ctx() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS applied_changes (session_id TEXT NOT NULL, change_id TEXT NOT NULL, "
                     "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (session_id, change_id))")
        for i in ids:
            conn.execute("INSERT INTO applied_changes (session_id, change_id) VALUES (?, ?)", (sid, i))
        conn.commit()


def test_the_bd721882_state_reads_three_applied_and_one_flagged(plan_db):
    sid = plan_db["sid"]
    _card(sid, [_change("c1aaaaaaaa", "_text_region_L88_148", score=8), _change("c2bbbbbbbb", "maybe_title_chat", "blocked", 4, ["llm"], "CHAT_USER_COLUMN is not defined"),
                _change("c3cccccccc", "chat_titles.py"), _change("c4dddddddd", "chat_titles.py")])
    _applied(sid, "c1aaaaaaaa", "c3cccccccc", "c4dddddddd")
    text = cl.ledger_system_block(sid, plan_build=False, agent_task=False)
    assert text.count("[applied]") == 3
    assert "[pending, QA blocked 4/10 (llm)] backend/services/chat_titles.py - maybe_title_chat (id c2bbbbbbbb): CHAT_USER_COLUMN is not defined" in text
    assert "resolve_change" in text and cl.session_has_open_flagged(sid)


def test_resolved_states_and_no_flagged_directive_when_nothing_is_open(plan_db):
    sid = plan_db["sid"]
    _card(sid, [_change("c1", "a"), _change("c2", "b", "blocked", 4, ["llm"], "x"), _change("c3", "c")])
    _applied(sid, "c1")
    cr.set_state(sid, "c2", "superseded", by="agent")
    cr.set_state(sid, "c3", "dismissed")
    text = cl.render_ledger(cl.session_changes(sid))
    assert "closed: inside another change" in text and "dismissed by the user" in text
    assert "resolve_change" not in text and not cl.session_has_open_flagged(sid)


def test_only_the_newest_card_per_file_counts(plan_db):
    sid = plan_db["sid"]
    _card(sid, [_change("old1", "a")], at="2026-01-01 10:00:00")
    _card(sid, [_change("new1", "a")], at="2026-01-01 11:00:00")
    assert [r["id"] for r in cl.session_changes(sid)] == ["new1"]


def test_ordinary_turns_are_byte_identical(plan_db):
    sid = plan_db["sid"]
    assert cl.ledger_system_block(sid, plan_build=False, agent_task=False) == ""  # no cards
    _card(sid, [_change("c1", "a")])
    assert cl.ledger_system_block(sid, plan_build=True, agent_task=False) == ""
    assert cl.ledger_system_block(sid, plan_build=False, agent_task=True) == ""
    assert cl.ledger_system_block("", plan_build=False, agent_task=False) == ""


def test_rows_are_capped_and_sibling_counts_are_exposed(plan_db):
    sid = plan_db["sid"]
    _card(sid, [_change(f"id{i:02d}xxxxxx", f"s{i}") for i in range(15)])
    text = cl.render_ledger(cl.session_changes(sid))
    assert text.count("\n") < 20 and "and 3 more" in text
    _applied(sid, "id00xxxxxx")
    assert cl.sibling_states(sid, "id01xxxxxx") == {"file": "backend/services/chat_titles.py", "total": 15, "applied": 1}


def test_meter_includes_the_same_block(plan_db, monkeypatch):
    from services.context_usage import compose_edit
    sid = plan_db["sid"]
    _card(sid, [_change("c1", "a", "blocked", 3, ["llm"], "bad")])
    payload = compose_edit.compose_edit_count_payload(
        draft="hi", chat_model="claude-sonnet-5-5", conversation_history=[], session_files=[], project_memory=None,
        session_summary="", web_search_enabled=False, user_id="user-a", session_id=sid)
    blocks = " ".join(str(b.get("text", "")) for b in payload["system_blocks"])
    assert "[CHANGE LEDGER]" in blocks
