"""Last-usage reader picks the peak row of the newest matching turn."""

from __future__ import annotations

import os
import tempfile
import unittest
import uuid


class LastUsageTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.mkdtemp()
        os.environ["SURGICALAI_STATE_DIR"] = self._tmpdir
        os.environ["DATABASE_URL"] = ""
        os.environ.pop("USAGE_TRACKING", None)
        import importlib
        import database
        importlib.reload(database)
        database.init_db()
        self.db = database
        # Ensure tracking on
        database.set_setting("usage_tracking", "true")

    def tearDown(self):
        try:
            del os.environ["SURGICALAI_STATE_DIR"]
        except KeyError:
            pass

    def _insert(self, **kwargs):
        conn = self.db.get_db_connection()
        try:
            row = {
                "id": str(uuid.uuid4()),
                "session_id": "s1",
                "turn_id": "t1",
                "user_id": "u1",
                "provider": "anthropic",
                "model": "claude-sonnet-5-5",
                "requested_model": "claude-sonnet-5-5",
                "purpose": "ask",
                "input_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "output_tokens": 0,
                "reasoning_tokens": 0,
                "web_search_calls": 0,
                "cost_nano_usd": 0,
                "price_version": "",
                "rates_json": "{}",
                "status": "ok",
                "estimated": 0,
                "unpriced": 0,
                "unattributed": 0,
                "provider_request_id": "",
                "latency_ms": 0,
                "service_tier": "",
            }
            row.update(kwargs)
            conn.execute(
                """
                INSERT INTO llm_usage_events (
                    id, session_id, turn_id, user_id, provider, model, requested_model,
                    purpose, input_tokens, cache_read_tokens, cache_write_tokens,
                    output_tokens, reasoning_tokens, web_search_calls,
                    cost_nano_usd, price_version, rates_json, status, estimated,
                    unpriced, unattributed, provider_request_id, latency_ms, service_tier
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"], row["session_id"], row["turn_id"], row["user_id"],
                    row["provider"], row["model"], row["requested_model"], row["purpose"],
                    row["input_tokens"], row["cache_read_tokens"], row["cache_write_tokens"],
                    row["output_tokens"], row["reasoning_tokens"], row["web_search_calls"],
                    row["cost_nano_usd"], row["price_version"], row["rates_json"],
                    row["status"], row["estimated"], row["unpriced"], row["unattributed"],
                    row["provider_request_id"], row["latency_ms"], row["service_tier"],
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def test_picks_peak_of_newest_turn(self):
        from services.context_usage.last_usage import last_usage_for_session

        self._insert(turn_id="old", input_tokens=9999, purpose="ask")
        self._insert(turn_id="new", input_tokens=100, cache_read_tokens=50, purpose="ask")
        self._insert(turn_id="new", input_tokens=40, purpose="ask")  # smaller
        # Wrong model ignored
        self._insert(turn_id="new2", model="gpt-6.2-sol", requested_model="gpt-6.2-sol",
                     input_tokens=50000, purpose="chat")
        # Wrong purpose ignored
        self._insert(turn_id="new3", input_tokens=80000, purpose="compaction")

        result = last_usage_for_session("s1", model="claude-sonnet-5-5", flush_timeout=0.1)
        self.assertIsNotNone(result)
        # compaction + wrong-model rows are excluded. Newest matching turn is "new"
        # (inserted after "old"); peak within that turn is 100+50=150.
        self.assertEqual(result["turn_id"], "new")
        self.assertEqual(result["input_tokens"], 150)

    def test_tracking_off_returns_none(self):
        from services.context_usage import last_usage as lu
        from services import usage_meter
        self.db.set_setting("usage_tracking", "false")
        usage_meter._tracking_cache = (0.0, False)
        self._insert(turn_id="t", input_tokens=10)
        self.assertIsNone(lu.last_usage_for_session("s1", model="claude-sonnet-5-5", flush_timeout=0.1))


if __name__ == "__main__":
    unittest.main()
