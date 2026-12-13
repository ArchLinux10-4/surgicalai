"""Plan hits are read back from the exact text plan_search writes."""
from __future__ import annotations

import uuid

import pytest

from services.plan_hits import (
    clean_hits,
    link_title,
    plan_hits_from_text,
    plans_lookup_done,
)

A = "11111111-2222-4333-8444-555555555555"
B = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def test_list_lines():
    text = (
        f'- [Billing retries](#plan/{A}) · chat "Billing" · updated 2026-12-01 · 1/3 steps done\n'
        f"- [Other](#plan/{B}) · chat deleted · updated 2026-12-02 · 0/0 steps done"
    )
    hits = plan_hits_from_text(text)
    assert [h["id"] for h in hits] == [A, B]
    assert hits[0]["title"] == "Billing retries"
    assert hits[0]["meta"].startswith('chat "Billing"')


def test_read_result_uses_only_the_first_line():
    text = f"[Billing retries](#plan/{A})\n\n# Plan\n\nSee also [Other](#plan/{B})\n- [x](#plan/{B})"
    assert [h["id"] for h in plan_hits_from_text(text)] == [A]


@pytest.mark.parametrize("text", ["No such plan.", "No plans matched.", "", None, "- not a plan line"])
def test_no_hits(text):
    assert plan_hits_from_text(text) == []


def test_limit_and_duplicates():
    ids = [str(uuid.uuid4()) for _ in range(8)]
    text = "\n".join(f"- [P{i}](#plan/{pid}) · x" for i, pid in enumerate(ids))
    assert [h["id"] for h in plan_hits_from_text(text)] == ids[:5]
    assert len(plan_hits_from_text(f"- [P](#plan/{A}) · x\n- [P](#plan/{A}) · x")) == 1


def test_link_title_keeps_the_link_valid():
    assert link_title("Fix [WIP] (v2)\nnow") == "Fix (WIP) (v2) now"
    assert link_title("   ") == "Plan"
    text = f"- [{link_title('A ] (#plan/x) b')}](#plan/{A}) · m"
    hits = plan_hits_from_text(text)
    assert [h["id"] for h in hits] == [A]


def test_clean_hits_drops_forged_ids_and_flattens_text():
    out = clean_hits([
        {"id": A, "title": "T\nx", "meta": "m"},
        {"id": "../../etc", "title": "bad"},
        {"id": A, "title": "dup"},
        "junk",
        {"title": "no id"},
    ])
    assert out == [{"id": A, "title": "T x", "meta": "m"}]
    assert clean_hits("nope") == []


def test_plans_lookup_done():
    row = {"kind": "plans", "status": "done", "plans": [{"id": A}]}
    assert plans_lookup_done([row])
    assert not plans_lookup_done([{**row, "status": "running"}])
    assert not plans_lookup_done([{**row, "plans": []}])
    assert not plans_lookup_done([{"kind": "search", "status": "done", "plans": [{"id": A}]}])
    assert not plans_lookup_done(None)


@pytest.fixture()
def db(monkeypatch, tmp_path):
    import database

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(database, "USE_POSTGRES", False)
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "hits.db"))
    database.init_db()
    return database


def _seed(db, user, title, chat="Billing"):
    sid, pid = str(uuid.uuid4()), str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute("INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)", (sid, chat, user))
        conn.execute(
            "INSERT INTO session_plans (id, session_id, user_id, title, markdown, version) VALUES (?, ?, ?, ?, ?, 1)",
            (pid, sid, user, title, f"# {title}\n\nSee [x](#plan/{B})"),
        )
        conn.commit()
    return pid


def test_round_trip_with_real_results(db):
    from services.plan_search import execute_plans_request

    mine = _seed(db, "user-a", "Retry [webhooks] (v2)", chat="Line one\nline two")
    theirs = _seed(db, "user-b", "Retry webhooks secret")

    found = plan_hits_from_text(execute_plans_request("user-a", {"action": "search", "query": "webhooks"}))
    assert [h["id"] for h in found] == [mine]
    assert found[0]["title"] == "Retry (webhooks) (v2)"

    listed = plan_hits_from_text(execute_plans_request("user-a", {"action": "list"}))
    assert [h["id"] for h in listed] == [mine]

    read = plan_hits_from_text(execute_plans_request("user-a", {"action": "read", "plan_id": mine}))
    assert [h["id"] for h in read] == [mine]

    assert plan_hits_from_text(execute_plans_request("user-a", {"action": "read", "plan_id": theirs})) == []
    assert theirs not in execute_plans_request("user-a", {"action": "list"})
