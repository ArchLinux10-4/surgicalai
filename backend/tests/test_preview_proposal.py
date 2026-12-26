"""Preview of unapplied changes: composed like Apply, run from a copy, folder untouched."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

import database  # noqa: E402
from services import preview_proposal as prop  # noqa: E402

APP = "export function App() {\n  return <h1>Old</h1>\n}\n"


@pytest.fixture
def chat(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "USE_POSTGRES", False)
    monkeypatch.setattr(database, "DB_DIR", tmp_path / "state", raising=False)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db", raising=False)
    database.init_db()
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "App.jsx").write_text(APP)
    (root / "node_modules" / "dep").mkdir(parents=True)
    (root / "node_modules" / "dep" / "i.js").write_text("1")
    (root / ".env.local").write_text("A=1")
    (root / ".gitignore").write_text("node_modules\n.env.local\n")
    (root / "package.json").write_text(json.dumps({"scripts": {"dev": "vite"}}))
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    sid = str(uuid.uuid4())
    from database import get_db_ctx
    from services.repo_apply import content_sha
    change = {
        "id": "c1", "original_code": "  return <h1>Old</h1>", "new_code": "  return <h1>New</h1>",
        "diff": "-Old\n+New", "description": "title",
        "symbol": {"name": "App", "full_path": "App", "symbol_type": "function", "start_line": 1,
                   "end_line": 3, "code": APP, "signature": "function App()"},
    }
    change["original_code"], change["new_code"] = APP.rstrip("\n"), APP.rstrip("\n").replace("Old", "New")
    result = {"changes_by_file": {"src/App.jsx": {"file_id": "f1", "filename": "src/App.jsx", "changes": [change]}},
              "new_files": [{"filename": "src/Hero.jsx", "content": "export const Hero = 1\n"}]}
    with get_db_ctx() as conn:
        for column in ("repo_path", "base_sha"):
            try:
                conn.execute(f"ALTER TABLE session_files ADD COLUMN {column} TEXT")
            except Exception:
                pass
        conn.execute("INSERT INTO session_files (id, session_id, filename, content, repo_path, base_sha) "
                     "VALUES ('f1', ?, 'src/App.jsx', ?, 'src/App.jsx', ?)", (sid, APP, content_sha(APP)))
        conn.execute("INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, 'assistant', ?)",
                     (str(uuid.uuid4()), sid, "__SURGICAL_RESULT__:" + json.dumps(result)))
        conn.commit()
    return sid, root


def _snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}


def test_proposal_is_composed_from_the_card(chat):
    sid, _root = chat
    files, failures = prop.proposed_files(sid)
    assert not failures
    got = {f["path"]: f["content"] for f in files}
    assert "<h1>New</h1>" in got["src/App.jsx"] and "Hero = 1" in got["src/Hero.jsx"]


def test_a_change_that_no_longer_fits_previews_nothing(chat):
    sid, _root = chat
    from database import get_db_ctx
    with get_db_ctx() as conn:
        conn.execute("UPDATE session_files SET content = 'something else entirely\\n' WHERE session_id = ?", (sid,))
        conn.commit()
    _files, failures = prop.proposed_files(sid)
    assert failures and "src/App.jsx" in failures[0]


@pytest.mark.skipif(sys.platform != "darwin", reason="clonefile is macOS only")
def test_the_copy_has_the_proposal_and_the_folder_is_untouched(chat):
    sid, root = chat
    before = _snapshot(root)
    files, _ = prop.proposed_files(sid)
    shadow = prop.sync_shadow(root, root, sid, files)
    assert "New" in (shadow / "src/App.jsx").read_text()
    assert (shadow / "src/Hero.jsx").is_file()
    assert (shadow / ".env.local").read_text() == "A=1"
    assert (shadow / "node_modules/dep/i.js").read_text() == "1"
    assert _snapshot(root) == before

    # Nothing proposed any more: the copy goes back to the folder's version.
    prop.sync_shadow(root, root, sid, [])
    assert (shadow / "src/App.jsx").read_text() == APP
    assert not (shadow / "src/Hero.jsx").exists()
    prop.remove_shadow(sid)
    assert not shadow.exists() and _snapshot(root) == before


def test_files_that_run_at_startup_need_a_yes(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "vite.config.js").write_text("import p from './scripts/seo.js'\n")
    (tmp_path / "scripts" / "seo.js").write_text("export * from '../src/pages'\n")
    (tmp_path / "src" / "pages.js").write_text("export const a = 1\n")
    rels = ["src/App.jsx", "src/pages.js", "package.json", "index.html"]
    assert prop.startup_code_touched(tmp_path, rels) == ["src/pages.js", "package.json"]


def test_one_card_can_be_previewed_by_its_ids(chat):
    sid, _root = chat
    assert [f["path"] for f in prop.proposed_files(sid, ["c1"])[0]] == ["src/App.jsx"]
    assert [f["path"] for f in prop.proposed_files(sid, ["src/Hero.jsx"])[0]] == ["src/Hero.jsx"]
    assert prop.files(sid, ["nope"]) == {"files": [], "failures": []}
