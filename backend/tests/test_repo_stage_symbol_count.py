"""Files staged from an open folder record how many symbols they contain.

Before: ``stage_path`` hard-coded ``symbol_count = 0`` on insert and never
touched it on re-stage, so the file list showed only "N lines" for files from
an open folder while uploaded and GitHub files showed "N sym" too.
"""
import pytest

from test_repositories import _repo, env  # noqa: F401  (fixture re-use)

PY = '''\
def alpha():
    return 1


def beta(x):
    return x + 1


class Gamma:
    def delta(self):
        return 2
'''


def _stage(env, rel):
    client = env["client"]
    folder = env["folder"]
    opened = env.setdefault("opened", client.post("/api/repositories/open", json={"path": str(folder)}).json())
    session = env.setdefault("session", client.post("/api/chat/sessions", json={
        "title": "Stage", "repository_id": opened["id"],
    }).json())
    res = client.post(f"/api/repositories/{opened['id']}/stage", json={
        "session_id": session["id"], "path": rel,
    })
    assert res.status_code == 200, res.text
    return res.json()


def _row(env, file_id):
    with env["db"].get_db_ctx() as conn:
        return dict(conn.execute(
            "SELECT symbol_count, lines, language FROM session_files WHERE id = ?", (file_id,),
        ).fetchone())


@pytest.fixture()
def staged_env(env):
    folder = _repo(env["tmp"] / "proj")
    (folder / "mod.py").write_text(PY, encoding="utf-8")
    env["folder"] = folder
    return env


def _expected(text, name):
    from services.ast_parser import ASTParser
    return len(ASTParser().parse(text, name).symbols)


def test_staging_a_code_file_records_its_symbol_count(staged_env):
    out = _stage(staged_env, "mod.py")
    row = _row(staged_env, out["id"])
    assert row["symbol_count"] == _expected(PY, "mod.py")
    assert row["symbol_count"] >= 3, "alpha, beta and Gamma at the least"
    assert row["lines"] == len(PY.splitlines())


def test_restaging_refreshes_the_count_when_the_file_changed_on_disk(staged_env):
    first = _stage(staged_env, "mod.py")
    bigger = PY + "\n\ndef epsilon():\n    return 3\n\n\ndef zeta():\n    return 4\n"
    (staged_env["folder"] / "mod.py").write_text(bigger, encoding="utf-8")
    second = _stage(staged_env, "mod.py")
    assert second["id"] == first["id"], "same row is updated"
    row = _row(staged_env, second["id"])
    assert row["symbol_count"] == _expected(bigger, "mod.py")
    assert row["symbol_count"] > _expected(PY, "mod.py")


def test_a_file_with_no_symbols_stages_with_zero(staged_env):
    (staged_env["folder"] / "notes.txt").write_text("just some notes\nnothing here\n", encoding="utf-8")
    out = _stage(staged_env, "notes.txt")
    assert _row(staged_env, out["id"])["symbol_count"] == 0


def test_a_parser_failure_never_blocks_staging(staged_env, monkeypatch):
    from services import ast_parser

    def boom(self, text, filename):
        raise RuntimeError("parser exploded")

    monkeypatch.setattr(ast_parser.ASTParser, "parse", boom)
    out = _stage(staged_env, "mod.py")
    row = _row(staged_env, out["id"])
    assert row["symbol_count"] == 0
    assert row["lines"] == len(PY.splitlines()), "the file itself was still staged"
    with staged_env["db"].get_db_ctx() as conn:
        stored = conn.execute("SELECT content FROM session_files WHERE id = ?", (out["id"],)).fetchone()["content"]
    assert stored == PY


def test_edited_files_keep_their_edits_and_are_not_reparsed(staged_env, monkeypatch):
    first = _stage(staged_env, "mod.py")
    with staged_env["db"].get_db_ctx() as conn:
        conn.execute("UPDATE session_files SET edited = 1, symbol_count = 42 WHERE id = ?", (first["id"],))
        conn.commit()
    again = _stage(staged_env, "mod.py")
    assert again["kept_edits"] is True
    assert _row(staged_env, first["id"])["symbol_count"] == 42
