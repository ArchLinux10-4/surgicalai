"""Every picker model must have an explicit context window entry."""

from __future__ import annotations

import unittest


class ContextWindowCoverageTests(unittest.TestCase):
    def test_all_picker_models_have_explicit_windows(self):
        from routers import settings as s
        from services import context_guard as cg

        missing = []
        for name in ("CLAUDE_MODELS", "OPENAI_MODELS", "GROK_MODELS"):
            for entry in getattr(s, name):
                mid = entry["id"] if isinstance(entry, dict) else entry
                _window, known = cg.context_window(mid)
                if not known:
                    missing.append(f"{name}:{mid}")
        self.assertEqual(
            missing,
            [],
            "Picker models missing from context_windows.json (would silently "
            f"use a fallback): {missing}",
        )


if __name__ == "__main__":
    unittest.main()
