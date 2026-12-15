"""
Tests for session file manifest — DB-backed file tracking across chat turns.

Validates:
  1. New files are classified as "new"
  2. Unchanged files across turns are classified as "unchanged"
  3. Modified files (same name, different content) are classified as "modified"
  4. Badge rendering for each status
  5. Hash stability
  6. Graceful fallback when no session_id
"""
import sqlite3
import sys
from pathlib import Path

import pytest

# Import the real implementation from the pipeline package. The old version of
# this test AST-extracted functions from the pre-split monolith into a stub
# namespace, which broke once helpers like _humanize_elapsed / _FILE_LISTED_ONLY
# were referenced and the code moved to services/pipeline/file_manifest.py.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from services.pipeline import file_manifest as _fm  # noqa: E402

_classify = _fm._classify_session_files
_badge = _fm._file_status_badge
_hash = _fm._file_content_hash
_FILE_NEW = _fm._FILE_NEW
_FILE_MODIFIED = _fm._FILE_MODIFIED
_FILE_UNCHANGED = _fm._FILE_UNCHANGED


@pytest.fixture(autouse=True)
def _manifest_db(tmp_path, monkeypatch):
    """Point the manifest's `from database import get_db_connection` at a temp
    SQLite file and capture _dlog events. Restored automatically."""
    import database

    db_path = str(tmp_path / "manifest.db")
    monkeypatch.setattr(database, "get_db_connection", lambda: sqlite3.connect(db_path))
    calls = []
    monkeypatch.setattr(_fm, "_dlog", lambda event, **kw: calls.append((event, kw)))
    return calls


# ═══════════════════════════════════════════════════════════════════════════════
# TESTS
# ═══════════════════════════════════════════════════════════════════════════════

class TestFileContentHash:
    def test_same_content_same_hash(self):
        assert _hash("hello world") == _hash("hello world")

    def test_different_content_different_hash(self):
        assert _hash("hello") != _hash("world")

    def test_hash_is_16_chars(self):
        assert len(_hash("test content")) == 16


class TestFileBadge:
    def test_new_badge(self):
        badge = _badge(_FILE_NEW)
        assert "NEW" in badge

    def test_modified_badge(self):
        badge = _badge(_FILE_MODIFIED)
        assert "MODIFIED" in badge

    def test_unchanged_badge(self):
        badge = _badge(_FILE_UNCHANGED)
        assert "UNCHANGED" in badge

    def test_empty_status_empty_badge(self):
        assert _badge("") == ""


class TestClassifySessionFiles:
    def test_first_turn_all_new(self):
        files = [
            {"filename": "App.tsx", "content": "export function App() {}"},
            {"filename": "screenshot.png", "content": "base64data", "file_type": "image"},
        ]
        result = _classify("session-1", files, [])
        assert result["App.tsx"]["status"] == _FILE_NEW
        assert result["screenshot.png"]["status"] == _FILE_NEW

    def test_second_turn_unchanged(self):
        files = [
            {"filename": "App.tsx", "content": "export function App() {}"},
        ]
        # Turn 1
        _classify("session-2", files, [])
        # Turn 2 — same files, some history
        history = [{"role": "user", "content": "fix the bug"}, {"role": "assistant", "content": "done"}]
        result = _classify("session-2", files, history)
        assert result["App.tsx"]["status"] == _FILE_UNCHANGED

    def test_modified_file_detected(self):
        files_v1 = [{"filename": "App.tsx", "content": "version 1"}]
        files_v2 = [{"filename": "App.tsx", "content": "version 2 with changes"}]
        # Turn 1
        _classify("session-3", files_v1, [])
        # Turn 2 — same filename, different content
        history = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]
        result = _classify("session-3", files_v2, history)
        assert result["App.tsx"]["status"] == _FILE_MODIFIED

    def test_new_file_added_second_turn(self):
        files_t1 = [{"filename": "App.tsx", "content": "app code"}]
        files_t2 = [
            {"filename": "App.tsx", "content": "app code"},
            {"filename": "new-screenshot.png", "content": "new image data", "file_type": "image"},
        ]
        # Turn 1
        _classify("session-4", files_t1, [])
        # Turn 2
        history = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]
        result = _classify("session-4", files_t2, history)
        assert result["App.tsx"]["status"] == _FILE_UNCHANGED
        assert result["new-screenshot.png"]["status"] == _FILE_NEW

    def test_no_session_id_returns_empty(self):
        files = [{"filename": "App.tsx", "content": "code"}]
        result = _classify("", files, [])
        assert result == {}

    def test_mixed_scenario_three_turns(self):
        """Turn 1: file A. Turn 2: file A + B. Turn 3: file A (modified) + B + C."""
        sid = "session-5"
        # Turn 1
        _classify(sid, [{"filename": "A.tsx", "content": "original A"}], [])
        # Turn 2
        h1 = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]
        r2 = _classify(sid, [
            {"filename": "A.tsx", "content": "original A"},
            {"filename": "B.py", "content": "file B"},
        ], h1)
        assert r2["A.tsx"]["status"] == _FILE_UNCHANGED
        assert r2["B.py"]["status"] == _FILE_NEW
        # Turn 3
        h2 = h1 + [{"role": "user", "content": "z"}, {"role": "assistant", "content": "w"}]
        r3 = _classify(sid, [
            {"filename": "A.tsx", "content": "modified A content"},
            {"filename": "B.py", "content": "file B"},
            {"filename": "C.css", "content": "new file C"},
        ], h2)
        assert r3["A.tsx"]["status"] == _FILE_MODIFIED
        assert r3["B.py"]["status"] == _FILE_UNCHANGED
        assert r3["C.css"]["status"] == _FILE_NEW

    def test_dlog_called_on_classify(self, _manifest_db):
        """Verify _dlog is called with file_manifest_classified event."""
        files = [{"filename": "test.py", "content": "print('hi')"}]
        _classify("session-dlog", files, [])
        events = [call[0] for call in _manifest_db]
        assert "file_manifest_classified" in events
