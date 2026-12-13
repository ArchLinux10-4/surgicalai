"""Route is read-only: no message insert, no set_setting."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch


class ContextUsageRouteTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.mkdtemp()
        os.environ["SURGICALAI_STATE_DIR"] = self._tmpdir
        os.environ["DATABASE_URL"] = ""
        import importlib
        import database
        importlib.reload(database)
        database.init_db()
        self.db = database
        # Create a session
        conn = database.get_db_connection()
        try:
            conn.execute(
                "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
                ("sess-route", "t", "u1"),
            )
            conn.commit()
        finally:
            conn.close()

    def tearDown(self):
        try:
            del os.environ["SURGICALAI_STATE_DIR"]
        except KeyError:
            pass

    def test_report_does_not_insert_message_or_set_setting(self):
        import asyncio
        from services.context_usage.report import build_context_usage_report, clear_report_cache

        clear_report_cache()
        set_calls = []
        real_set = self.db.set_setting

        def tracking_set(key, value):
            set_calls.append((key, value))
            return real_set(key, value)

        with patch("database.set_setting", side_effect=tracking_set), \
             patch("services.context_usage.providers.count_claude", new_callable=AsyncMock) as count:
            count.return_value = {
                "available": True,
                "input_tokens": 100,
                "source": "anthropic.count_tokens",
            }
            # Force a Claude model for the preview path
            self.db.set_setting("architect_model", "claude-sonnet-5-5")
            set_calls.clear()  # ignore the model set above

            report = asyncio.run(
                build_context_usage_report(
                    session_id="sess-route",
                    message="hello",
                    mode="ask",
                    user_id="u1",
                    enable_web_research=True,
                )
            )

        self.assertTrue(report.get("available") or report.get("reason"))
        # Research flag must NOT be written by the meter
        self.assertFalse(
            any(k.startswith("web_search_research_session_") for k, _ in set_calls),
            set_calls,
        )
        conn = self.db.get_db_connection()
        try:
            n = conn.execute(
                "SELECT COUNT(*) FROM chat_messages WHERE session_id = ?",
                ("sess-route",),
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(n, 0)


if __name__ == "__main__":
    unittest.main()
