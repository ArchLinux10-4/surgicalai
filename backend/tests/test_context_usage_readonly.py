"""Context-usage meter must not mutate session_file_manifest."""

from __future__ import annotations

import os
import tempfile
import unittest


class ContextUsageReadonlyTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.mkdtemp()
        os.environ["SURGICALAI_STATE_DIR"] = self._tmpdir
        os.environ["DATABASE_URL"] = ""
        # Fresh import so the DB path binds to this temp dir.
        import importlib
        import database
        importlib.reload(database)
        database.init_db()
        self.db = database

    def tearDown(self):
        try:
            del os.environ["SURGICALAI_STATE_DIR"]
        except KeyError:
            pass

    def _snapshot_manifest(self, session_id: str):
        conn = self.db.get_db_connection()
        try:
            rows = conn.execute(
                "SELECT filename, content_hash, first_seen_turn, last_seen_turn, ever_full_shown "
                "FROM session_file_manifest WHERE session_id = ? ORDER BY filename",
                (session_id,),
            ).fetchall()
            return [tuple(r) for r in rows]
        finally:
            conn.close()

    def test_classify_persist_false_does_not_write(self):
        from services.pipeline.file_manifest import (
            _classify_session_files,
            _ensure_file_manifest_table,
        )

        session_id = "sess-readonly-1"
        _ensure_file_manifest_table()
        before = self._snapshot_manifest(session_id)
        files = [{"filename": "a.py", "content": "print(1)\n"}]
        result = _classify_session_files(session_id, files, [], persist=False)
        after = self._snapshot_manifest(session_id)
        self.assertEqual(before, after)
        self.assertIn("a.py", result)
        self.assertEqual(result["a.py"]["status"], "new")

    def test_build_natural_file_context_mark_shown_false(self):
        from services.pipeline.file_manifest import (
            _classify_session_files,
            _ensure_file_manifest_table,
            _mark_files_full_shown,
        )
        from services.pipeline.file_context import _build_natural_file_context

        session_id = "sess-readonly-2"
        _ensure_file_manifest_table()
        files = [{"filename": "b.py", "content": "def hello():\n    return 1\n", "file_type": "code"}]
        # Seed a real manifest row the way a production turn would.
        _classify_session_files(session_id, files, [], persist=True)
        _mark_files_full_shown(session_id, ["b.py"])
        before = self._snapshot_manifest(session_id)
        self.assertTrue(any(r[4] == 1 for r in before))

        statuses = _classify_session_files(session_id, files, [], persist=False)
        symbol_maps = {"b.py": (None, files[0])}
        _build_natural_file_context(
            files,
            symbol_maps,
            "fix hello",
            session_id=session_id,
            file_statuses=statuses,
            mark_shown=False,
        )
        after = self._snapshot_manifest(session_id)
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
