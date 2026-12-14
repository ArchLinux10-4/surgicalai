"""Composer parity: Edit messages and Ask/Plan system assembly match helpers."""

from __future__ import annotations

import unittest


class ComposeParityTests(unittest.TestCase):
    def test_edit_messages_double_user(self):
        from services.context_usage.compose_edit import build_edit_messages

        history = [
            {"role": "user", "content": "earlier"},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "fix login"},
        ]
        messages = build_edit_messages(
            conversation_history=history,
            user_request="fix login\n\nFiles available in this session: a.py",
            session_files=[],
        )
        # History already ends with the user turn; Edit appends user_request again.
        user_roles = [m for m in messages if m["role"] == "user"]
        self.assertGreaterEqual(len(user_roles), 2)
        self.assertEqual(messages[-1]["content"], "fix login\n\nFiles available in this session: a.py")
        self.assertTrue(any(m["content"] == "fix login" for m in messages[:-1]))

    def test_ask_plan_system_uses_shared_composer(self):
        from services.context_usage.compose_ask_plan import build_ask_plan_system_and_messages

        built = build_ask_plan_system_and_messages(
            messages=[{"role": "user", "content": "what is this?"}],
            chat_model="claude-sonnet-5-5",
            session_files=[],
            project_memory=None,
            session_summary="",
            pinned_context=None,
            symbol_context=None,
            file_content=None,
            web_search_enabled=False,
            user_id="",
            session_id="s-test",
            gates={
                "ask_plan_has_files": False,
                "ask_plan_is_ollama": False,
                "local_tool_turn": False,
                "gh_nat_enabled": False,
                "gh_known_repos": [],
                "gh_session_target": None,
                "aws_connected": False,
                "oa_search_enabled": False,
                "ask_plan_websearch": False,
                "ask_plan_mcp": False,
                "ask_plan_mcp_guidance": "",
                "repo_tools": False,
                "git_tools": False,
                "local_tools": False,
                "browser_agent_tools": False,
                "screenshot_app_tools": False,
                "deploy_watch_tools": False,
                "process_tools": False,
                "ask_plan_sheet_enabled": False,
                "plans_tools": False,
                "ask_plan_tools_enabled": False,
                "claude_web_search": False,
                "is_claude": True,
                "is_gpt": False,
                "is_grok": False,
                "max_rounds": 60,
            },
        )
        self.assertIn("system_prompt", built)
        self.assertTrue(built["system_prompt"])
        self.assertEqual(built["all_messages"][0]["role"], "system")
        self.assertEqual(built["all_messages"][-1]["content"], "what is this?")

    def test_edit_file_context_readonly_no_write(self):
        import os
        import tempfile
        import importlib

        tmp = tempfile.mkdtemp()
        os.environ["SURGICALAI_STATE_DIR"] = tmp
        os.environ["DATABASE_URL"] = ""
        import database
        importlib.reload(database)
        database.init_db()

        from services.context_usage.compose_edit import build_edit_file_context
        from services.pipeline.file_manifest import _ensure_file_manifest_table

        sid = "parity-ro"
        _ensure_file_manifest_table()
        conn = database.get_db_connection()
        before = conn.execute(
            "SELECT * FROM session_file_manifest WHERE session_id = ?", (sid,)
        ).fetchall()
        conn.close()

        build_edit_file_context(
            session_files=[{"filename": "x.py", "content": "x=1\n", "file_type": "code"}],
            user_request="look at x",
            conversation_history=[],
            project_memory=None,
            session_summary="",
            session_id=sid,
            user_id="",
            persist=False,
            mark_shown=False,
        )
        conn = database.get_db_connection()
        after = conn.execute(
            "SELECT * FROM session_file_manifest WHERE session_id = ?", (sid,)
        ).fetchall()
        conn.close()
        self.assertEqual([tuple(r) for r in before], [tuple(r) for r in after])


if __name__ == "__main__":
    unittest.main()
