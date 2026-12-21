"""Step 5: change_resolutions is separate from applied_changes, owner-checked, idempotent, additive, purged."""
from services import change_resolutions as cr
from tests.test_session_idor import _create_session, idor_env  # noqa: F401

A, B = {"X-Test-User": "user-a"}, {"X-Test-User": "user-b"}


def test_dismiss_is_owner_only_and_listed_without_touching_applied(idor_env):
    db, client = idor_env["db"], idor_env["client"]
    sid = _create_session(db, "user-a")
    assert client.post(f"/api/surgical/resolutions/{sid}/c1", json={"state": "dismissed"}, headers=B).status_code == 403
    assert client.post(f"/api/surgical/resolutions/{sid}/c1", json={"state": "dismissed"}, headers=A).status_code == 200
    got = client.get(f"/api/surgical/applied/{sid}", headers=A).json()
    assert got["applied_ids"] == []  # a dismissed change is never "applied"
    assert got["resolved"] == [{"id": "c1", "state": "dismissed", "by": "user", "reason": ""}]


def test_users_cannot_write_proof_states_and_bad_states_are_rejected(idor_env):
    db, client = idor_env["db"], idor_env["client"]
    sid = _create_session(db, "user-a")
    for state in ("superseded", "already_applied", "applied", ""):
        assert client.post(f"/api/surgical/resolutions/{sid}/c1", json={"state": state}, headers=A).status_code == 400


def test_first_state_wins_and_undo_clears(idor_env):
    db, client = idor_env["db"], idor_env["client"]
    sid = _create_session(db, "user-a")
    assert cr.set_state(sid, "c1", "superseded", by="agent", reason="inside c0", proof="contained")
    client.post(f"/api/surgical/resolutions/{sid}/c1", json={"state": "dismissed"}, headers=A)
    assert cr.list_resolved(sid)[0]["state"] == "superseded"  # a click never downgrades a proof
    assert client.delete(f"/api/surgical/resolutions/{sid}/c1", headers=A).status_code == 200
    assert cr.list_resolved(sid) == []
    assert not cr.set_state(sid, "c1", "applied")


def test_old_clients_still_get_applied_ids(idor_env):
    db, client = idor_env["db"], idor_env["client"]
    sid = _create_session(db, "user-a")
    client.post(f"/api/surgical/applied/{sid}/c9", headers=A)
    body = client.get(f"/api/surgical/applied/{sid}", headers=A).json()
    assert body["applied_ids"] == ["c9"] and body["resolved"] == []


def test_deleting_the_chat_removes_its_resolutions(idor_env):
    db, client = idor_env["db"], idor_env["client"]
    sid = _create_session(db, "user-a")
    cr.set_state(sid, "c1", "dismissed")
    assert client.delete(f"/api/chat/sessions/{sid}", headers=A).status_code == 200
    assert cr.list_resolved(sid) == []


def test_folder_refresh_counts_resolved_as_done_but_not_applied(idor_env):
    import json
    import uuid
    from database import get_db_ctx
    from services import folder_refresh as fr
    db = idor_env["db"]
    sid = _create_session(db, "user-a")
    card = {"changes_by_file": {"a.py": {"filename": "a.py", "changes": [{"id": "c1", "diff": "+x", "qa_result": {"verdict": "blocked"}}]}}}
    with get_db_ctx() as conn:
        conn.execute("INSERT INTO chat_messages (id, session_id, role, content) VALUES (?,?,?,?)",
                     (str(uuid.uuid4()), sid, "assistant", "__NATURAL_AND_RESULT__:" + json.dumps({"text": "", "result": card})))
        conn.commit()
        before = fr._stored_cards(conn, sid, set())
    cr.set_state(sid, "c1", "dismissed")
    with get_db_ctx() as conn:
        after = fr._stored_cards(conn, sid, set())
        applied = conn.execute("SELECT 1 FROM applied_changes WHERE session_id=?", (sid,)).fetchall()
    assert before and not after  # pending before the dismiss, nothing pending after it
    assert not applied


def test_proof_and_resolve_endpoints(idor_env):
    from tests.test_change_ledger import _applied, _card, _change
    from tests.test_change_resolve import PATH, REGION_NEW, _flagged, _span
    db, client = idor_env["db"], idor_env["client"]
    sid = _create_session(db, "user-a")
    _card(sid, [_span(_change("regionaaaa", "r"), 88, 148, REGION_NEW), _flagged()], PATH)
    _applied(sid, "regionaaaa")
    assert client.get(f"/api/surgical/proof/{sid}/dupdupdup", headers=B).status_code == 403
    proof = client.get(f"/api/surgical/proof/{sid}/dupdupdup", headers=A).json()
    assert proof["proven"] and proof["state"] == "superseded"
    assert cr.list_resolved(sid) == []  # reading the proof writes nothing
    assert client.post(f"/api/surgical/resolve/{sid}/dupdupdup", headers=B).status_code == 403
    assert client.post(f"/api/surgical/resolve/{sid}/dupdupdup", headers=A).json() == {"ok": True, "state": "superseded"}
    assert cr.list_resolved(sid)[0]["by"] == "user"
    assert client.post(f"/api/surgical/resolve/{sid}/unknown", headers=A).status_code == 409
