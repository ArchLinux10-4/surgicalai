"""HTML iframe preview: signed ?pt= tokens and session ownership."""
import os
import sys
import uuid

import pytest
from fastapi import HTTPException

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from auth_test_utils import fake_request  # noqa: E402


@pytest.fixture()
def preview_db(tmp_path, monkeypatch):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "preview_auth.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    fid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "user-a"),
        )
        conn.execute(
            "INSERT INTO session_files (id, session_id, filename, content, language) "
            "VALUES (?, ?, ?, ?, ?)",
            (fid, sid, "index.html", "<html><body>hi</body></html>", "html"),
        )
        conn.commit()
    from routers import session_files as sf

    return {"db": db, "sf": sf, "sid": sid, "fid": fid}


def test_preview_token_round_trip():
    from auth_utils import create_preview_token, verify_preview_token

    sid, fid = str(uuid.uuid4()), str(uuid.uuid4())
    token = create_preview_token(sid, fid, ttl_s=60)
    assert verify_preview_token(token, sid, fid)
    assert not verify_preview_token(token, sid, str(uuid.uuid4()))
    assert not verify_preview_token(token, str(uuid.uuid4()), fid)


def test_preview_token_not_a_login_token():
    from auth_utils import create_preview_token, decode_token

    sid, fid = str(uuid.uuid4()), str(uuid.uuid4())
    token = create_preview_token(sid, fid)
    payload = decode_token(token)
    assert payload.get("typ") == "preview"
    assert "sub" not in payload
    with pytest.raises(KeyError):
        _ = payload["sub"]


def test_preview_get_without_auth_or_token_fails(preview_db):
    sf = preview_db["sf"]
    with pytest.raises(HTTPException) as exc:
        sf.preview_session_file(preview_db["sid"], preview_db["fid"], fake_request(user_id=""))
    assert exc.value.status_code == 401


def test_preview_get_with_valid_pt_succeeds(preview_db):
    from auth_utils import create_preview_token

    sf = preview_db["sf"]
    pt = create_preview_token(preview_db["sid"], preview_db["fid"])
    req = fake_request(user_id="")
    req.query_params = {"pt": pt}
    resp = sf.preview_session_file(preview_db["sid"], preview_db["fid"], req)
    assert b"hi" in resp.body
    assert "text/html" in resp.media_type


def test_preview_get_with_wrong_file_pt_fails(preview_db):
    from auth_utils import create_preview_token

    sf = preview_db["sf"]
    other = str(uuid.uuid4())
    pt = create_preview_token(preview_db["sid"], other)
    req = fake_request(user_id="")
    req.query_params = {"pt": pt}
    with pytest.raises(HTTPException) as exc:
        sf.preview_session_file(preview_db["sid"], preview_db["fid"], req)
    assert exc.value.status_code == 401


def test_preview_url_post_returns_signed_path(preview_db):
    sf = preview_db["sf"]
    out = sf.preview_session_file_url(
        preview_db["sid"], preview_db["fid"], fake_request(user_id="user-a"),
    )
    assert out["url"].startswith(f"/api/chat/{preview_db['sid']}/files/{preview_db['fid']}/preview?pt=")


def test_preview_get_with_bearer_still_works(preview_db):
    sf = preview_db["sf"]
    resp = sf.preview_session_file(
        preview_db["sid"], preview_db["fid"], fake_request(user_id="user-a"),
    )
    assert b"hi" in resp.body