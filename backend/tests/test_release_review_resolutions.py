"""A change proven redundant does not block a release review; one that was only dismissed still does."""
import json

from services import release_review as rr
from tests.test_release_candidate import folder  # noqa: F401
from tests.test_release_review import turn  # noqa: F401


def _add_blocked_duplicate(db):
    result = {"changes_by_file": {"version": {"file_id": "file", "changes": [
        {"id": "change"}, {"id": "dup", "qa_result": {"verdict": "blocked"}}]}}}
    db.execute("UPDATE chat_messages SET content=? WHERE id='answer'",
               ("__NATURAL_AND_RESULT__:" + json.dumps({"result": result}),))


def _state(db, state):
    rr  # noqa: B018
    db.execute("CREATE TABLE IF NOT EXISTS change_resolutions (session_id TEXT NOT NULL, change_id TEXT NOT NULL, "
               "state TEXT NOT NULL, resolved_by TEXT, reason TEXT, proof TEXT, created_at, PRIMARY KEY (session_id, change_id))")
    db.execute("INSERT INTO change_resolutions (session_id, change_id, state) VALUES ('s','dup',?)", (state,))


def test_a_blocked_unapplied_change_fails_the_review(turn):
    root, db, data = turn
    _add_blocked_duplicate(db)
    assert not rr.review("s", "u", data)["ok"]


def test_a_dismissed_change_still_fails_the_review(turn):
    root, db, data = turn
    _add_blocked_duplicate(db)
    _state(db, "dismissed")
    assert not rr.review("s", "u", data)["ok"]


def test_a_proven_redundant_change_does_not_block_the_review(turn):
    root, db, data = turn
    _add_blocked_duplicate(db)
    _state(db, "superseded")
    assert rr.review("s", "u", data)["ok"]
