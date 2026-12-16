"""JS/TS write gate: plan builds must not silently write syntax-broken .tsx/.ts."""

from __future__ import annotations

import uuid
import pytest

# A small valid component, so the test does not depend on what the real frontend file says today.
# It was reading InlineDiffCard.tsx and broke when that file's badge text changed.
_TSX = """import React from 'react'

export function ConfidenceBadge({ label, score }: { label: string; score: number }) {
  return (
    <span className="badge">
      {label} {score}/10
    </span>
  )
}
"""


@pytest.fixture()
def apply_env(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "wgjs.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    fid = str(uuid.uuid4())
    content = _TSX
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "u"),
        )
        conn.execute(
            "INSERT INTO session_files (id, session_id, filename, content, language) "
            "VALUES (?, ?, ?, ?, ?)",
            (fid, sid, "frontend/src/components/InlineDiffCard.tsx", content, "tsx"),
        )
        conn.commit()
    return {"sid": sid, "fid": fid, "content": content, "db": db}


def _broken_edit(content: str) -> tuple[str, str]:
    """One exact-match splice that leaves a tree-sitter syntax error."""
    old = "{label} {score}/10"
    assert old in content, "fixture missing the badge label"
    new = "{label} {score}/10 {{{"
    return old, new


def test_broken_tsx_is_written_today_without_enforce(apply_env, monkeypatch):
    """Documents the gap: default/off writes a syntax-broken .tsx file."""
    from services.build_apply import apply_segment_result
    from services.syntax_validator import validate_syntax

    monkeypatch.setenv("SURGICALAI_WRITE_GATE_JS", "off")
    # Also clear any DB setting the fixture might inherit.
    import database as db
    with db.get_db_ctx() as conn:
        try:
            conn.execute("DELETE FROM settings WHERE key = ?", ("write_gate_js",))
            conn.commit()
        except Exception:
            pass

    from services import write_gate
    monkeypatch.setattr(write_gate, "_js_mode", lambda: "off")

    sid, fid, content = apply_env["sid"], apply_env["fid"], apply_env["content"]
    old, new = _broken_edit(content)
    assert validate_syntax(content.replace(old, new, 1), "InlineDiffCard.tsx")

    parsed = {
        "changes_by_file": {
            "frontend/src/components/InlineDiffCard.tsx": {
                "filename": "frontend/src/components/InlineDiffCard.tsx",
                "file_id": fid,
                "changes": [{
                    "id": "c-broken",
                    "symbol": {
                        "name": "ConfidenceBadge",
                        "full_path": "ConfidenceBadge",
                        "symbol_type": "function",
                        "start_line": 1,
                        "end_line": 1,
                        "code": old,
                    },
                    "original_code": old,
                    "new_code": new,
                    "diff": f"-{old}\n+{new}",
                    "description": "break syntax",
                    "operations": [{"find": old, "replace": new}],
                }],
            },
        },
        "new_files": [],
    }
    out = apply_segment_result(sid, parsed)
    assert "c-broken" in out["applied_ids"]
    assert not any(f.get("code") == "syntax_check_failed" for f in out["failed"])
    with apply_env["db"].get_db_ctx() as conn:
        row = conn.execute(
            "SELECT content FROM session_files WHERE id = ?", (fid,),
        ).fetchone()
        assert "{{{ " in row["content"] or "{{{" in row["content"]


def test_check_write_holds_tsx_when_enforce(monkeypatch):
    from services.write_gate import check_write
    from services import write_gate as wg

    monkeypatch.setattr(wg, "_js_mode", lambda: "enforce")
    content = _TSX
    old, new = _broken_edit(content)
    after = content.replace(old, new, 1)
    held = check_write("frontend/src/components/InlineDiffCard.tsx", content, after)
    assert held
    assert "InlineDiffCard.tsx" in held


def test_check_write_shadow_does_not_hold(monkeypatch):
    from services.write_gate import check_write
    from services import write_gate as wg

    monkeypatch.setattr(wg, "_js_mode", lambda: "shadow")
    content = _TSX
    old, new = _broken_edit(content)
    after = content.replace(old, new, 1)
    assert check_write("frontend/src/components/InlineDiffCard.tsx", content, after) is None


def test_enforce_apply_holds_broken_tsx(apply_env, monkeypatch):
    from services.build_apply import apply_segment_result
    from services import write_gate as wg

    monkeypatch.setattr(wg, "_js_mode", lambda: "enforce")
    sid, fid, content = apply_env["sid"], apply_env["fid"], apply_env["content"]
    old, new = _broken_edit(content)
    parsed = {
        "changes_by_file": {
            "frontend/src/components/InlineDiffCard.tsx": {
                "filename": "frontend/src/components/InlineDiffCard.tsx",
                "file_id": fid,
                "changes": [{
                    "id": "c-broken",
                    "symbol": {
                        "name": "ConfidenceBadge",
                        "full_path": "ConfidenceBadge",
                        "symbol_type": "function",
                        "start_line": 1,
                        "end_line": 1,
                        "code": old,
                    },
                    "original_code": old,
                    "new_code": new,
                    "diff": f"-{old}\n+{new}",
                    "description": "break syntax",
                    "operations": [{"find": old, "replace": new}],
                }],
            },
        },
        "new_files": [],
    }
    out = apply_segment_result(sid, parsed)
    assert "c-broken" not in out["applied_ids"]
    assert any(f.get("code") == "syntax_check_failed" for f in out["failed"])
    with apply_env["db"].get_db_ctx() as conn:
        row = conn.execute(
            "SELECT content FROM session_files WHERE id = ?", (fid,),
        ).fetchone()
        assert row["content"] == content
