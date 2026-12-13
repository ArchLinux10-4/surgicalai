"""Provider counters: no char heuristics; SDK/mapping failures return unavailable."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch


class ProviderCounterTests(unittest.TestCase):
    def test_claude_missing_method_unavailable(self):
        import asyncio
        from services.context_usage.providers import count_claude

        client = MagicMock()
        client.messages = MagicMock(spec=[])  # no count_tokens
        with patch("services.pipeline.llm_calls._get_anthropic_key", return_value="sk-test"), \
             patch("anthropic.AsyncAnthropic", return_value=client):
            result = asyncio.run(
                count_claude(model="claude-sonnet-5-5", system=[], messages=[], user_id="u")
            )
        self.assertFalse(result["available"])
        self.assertIn("sdk_missing", result["reason"])

    def test_openai_unmappable_messages(self):
        import asyncio
        from services.context_usage.providers import count_openai

        client = MagicMock()
        client.responses.input_tokens.count = MagicMock()
        with patch("services.pipeline.llm_calls._get_client", return_value=client), \
             patch(
                 "services.gpt_reasoning._convert_messages_to_responses_input",
                 return_value=None,
             ):
            result = asyncio.run(
                count_openai(model="gpt-6.2-sol", messages=[{"role": "user", "content": "hi"}], user_id="u")
            )
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "unmappable_messages")
        client.responses.input_tokens.count.assert_not_called()

    def test_claude_sums_input_tokens(self):
        import asyncio
        from services.context_usage.providers import count_claude

        resp = MagicMock()
        resp.input_tokens = 1234
        client = MagicMock()
        client.messages.count_tokens = AsyncMock(return_value=resp)
        with patch("services.pipeline.llm_calls._get_anthropic_key", return_value="sk-test"), \
             patch("anthropic.AsyncAnthropic", return_value=client):
            result = asyncio.run(
                count_claude(
                    model="claude-sonnet-5-5",
                    system=[{"type": "text", "text": "sys"}],
                    messages=[{"role": "user", "content": "hi"}],
                    user_id="u",
                )
            )
        self.assertTrue(result["available"])
        self.assertEqual(result["input_tokens"], 1234)
        self.assertEqual(result["source"], "anthropic.count_tokens")

    def test_no_estimate_imports_in_providers(self):
        import inspect
        from services.context_usage import providers
        src = inspect.getsource(providers)
        self.assertNotIn("estimate_tokens", src)
        self.assertNotIn("context_guard.estimate", src)


if __name__ == "__main__":
    unittest.main()
