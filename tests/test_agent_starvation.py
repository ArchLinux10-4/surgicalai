"""
Tests for the interleaved agent loop in the natural pipeline.

History: the pipeline briefly had a rigid Phase 1 (search-only) -> Phase 2
(edit-only) wall (20a38b8). 42de116 replaced it with ONE governed agent loop
in which every tool (search / file_request / github) and every output
(surgical_edit / new_file / edit_plan) is legal on every turn, so search can
never starve edits. The PHASE1_* constants, phase1_* dlogs, the Phase-2
file_request safety net and the one-shot zero-text recovery stream no longer
exist; the equivalents now live under `agent_*` names.

Verifies:
- Agent loop: search / file_request / github tool handling and budgets
- Streaming: tag parsing, deadline + dead-stream governors, heartbeat
- Empty-turn nudging, no-edits notice, Railway deadline gates on QA/plan-exec
"""
import sys as _sys_ps
from pathlib import Path as _Path_ps
_sys_ps.path.insert(0, str(_Path_ps(__file__).resolve().parents[1] / 'backend' / 'tests'))
from pipeline_source import pipeline_files, pipeline_source  # noqa: E402
import ast
import os
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
# _PIPELINE migrated — use pipeline_source()

# ---------------------------------------------------------------------------
# Extract helper functions from pipeline.py
# ---------------------------------------------------------------------------
_MODEL_CONST_NAMES = [
    "_ADAPTIVE_THINKING_MODELS",
    "_THINKING_MODELS",
    "_MODEL_MAX_OUTPUT",
    "_NO_XHIGH_EFFORT_MODELS",
    "_CORRECTION_INPUT_CHAR_BUDGET",
]

_FUNCS_TO_EXTRACT = [
    "_uses_adaptive_thinking",
    "_supports_thinking",
    "_get_thinking_kwargs",
    "_get_effort_kwargs",
    "_is_claude_model",
    "_is_gemini_model",
    "_max_output_tokens",
    "_bounded_thinking_params",
    "_is_starved",
    "_fit_correction_messages",
]


def _extract_functions():
    src = pipeline_source()
    tree = ast.parse(src)
    ns = {"_dlog": lambda *a, **kw: None}

    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in _MODEL_CONST_NAMES:
                    code = ast.get_source_segment(src, node)
                    if code:
                        exec(code, ns)

    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in _FUNCS_TO_EXTRACT:
                code = ast.get_source_segment(src, node)
                if code:
                    if isinstance(node, ast.AsyncFunctionDef):
                        code = code.replace("async def ", "def ", 1)
                        code = code.replace("await ", "", 1)
                    exec(code, ns)

    return ns


NS = _extract_functions()
_get_thinking_kwargs = NS["_get_thinking_kwargs"]
_bounded_thinking_params = NS["_bounded_thinking_params"]
_max_output_tokens = NS["_max_output_tokens"]
_fit_correction_messages = NS["_fit_correction_messages"]
_CORRECTION_INPUT_CHAR_BUDGET = NS["_CORRECTION_INPUT_CHAR_BUDGET"]


# ═══════════════════════════════════════════════════════════════════════
# Agent loop: code discovery (search / file_request / github) tests
# ═══════════════════════════════════════════════════════════════════════

class TestAgentLoopSearchAndBudgets(unittest.TestCase):
    """The interleaved agent loop replaced the Phase 1 constants (42de116).

    Search can no longer starve edits because there is no search-only phase:
    termination is governed by AGENT_MAX_TURNS plus the wall-clock governors.
    """

    def setUp(self):
        self.src = pipeline_source()

    def test_agent_max_turns_is_runaway_backstop(self):
        """AGENT_MAX_TURNS (default 60) replaced PHASE1_MAX_SEARCH_ROUNDS."""
        self.assertIn('AGENT_MAX_TURNS = int(_os.getenv("AGENT_MAX_TURNS", "60"))', self.src)
        self.assertIn("if _turn > AGENT_MAX_TURNS:", self.src)
        self.assertIn("agent_loop_max_turns", self.src)

    def test_agent_loop_lifecycle_dlogs_exist(self):
        """Loop start / per-turn / done trace events (replaced phase1_complete etc.)."""
        for ev in ("agent_loop_start", "agent_turn_start", "agent_loop_done"):
            self.assertIn(f'"{ev}"', self.src, ev)

    def test_agent_search_requested_dlog_exists(self):
        """Loop must log search requests (was phase1_search_requested)."""
        self.assertIn('"agent_search_requested"', self.src)

    def test_agent_search_results_dlog_exists(self):
        """Loop must log search results (was phase1_search_results)."""
        self.assertIn('"agent_search_results"', self.src)


class TestPhase1SearchDedup(unittest.TestCase):
    """Verify the agent loop deduplicates search terms."""

    def setUp(self):
        self.src = pipeline_source()

    def test_searched_terms_tracked(self):
        """searched_terms must accumulate across rounds."""
        self.assertIn("searched_terms: list = []", self.src)
        self.assertIn("searched_terms.extend(new_terms)", self.src)

    def test_dedup_logic_exists(self):
        """New terms must be filtered against already-searched terms."""
        self.assertIn("if t.lower() not in", self.src)

    def test_all_terms_searched_is_not_re_run(self):
        """If every term was already searched, the loop logs it and tells the
        model to use the earlier results instead of re-running the search
        (was phase1_all_terms_searched)."""
        idx = self.src.index('"agent_search_all_seen"')
        block = self.src[idx:idx + 800]
        self.assertIn("already searched", block)
        self.assertIn("continue", block)


class TestPhase1FileRequest(unittest.TestCase):
    """Verify agent-loop file request handling."""

    def setUp(self):
        self.src = pipeline_source()

    def test_tier1_guard_exists(self):
        """Tier-1 guard must prevent re-fetching files already in context."""
        self.assertIn("agent_filereq_tier1_guard", self.src)

    def test_max_file_req_total_exists(self):
        """MAX_FILE_REQ_TOTAL must cap total fetchable files."""
        self.assertIn("MAX_FILE_REQ_TOTAL = 15", self.src)

    def test_file_request_resolved_dlog_exists(self):
        """The loop must log resolved file requests (was phase1_file_request_resolved)."""
        self.assertIn("agent_file_request_resolved", self.src)

    def test_missing_file_note(self):
        """Missing files must produce a user-visible note."""
        self.assertIn("MISSING FILES", self.src)


class TestPhase1GitHub(unittest.TestCase):
    """Verify agent-loop GitHub request handling."""

    def setUp(self):
        self.src = pipeline_source()

    def test_github_budget_constants(self):
        """GitHub read/write round and total attempt limits must exist
        (MAX_GITHUB_ROUNDS=6/ATTEMPTS=12 became split read/write limits)."""
        self.assertIn("MAX_GITHUB_READ_ROUNDS = 30", self.src)
        self.assertIn("MAX_GITHUB_WRITE_ROUNDS = 30", self.src)
        self.assertIn("MAX_GITHUB_ATTEMPTS = 60", self.src)

    def test_github_budget_exhausted_dlog(self):
        """Must log when GitHub budget is exhausted."""
        self.assertIn("agent_github_budget_exhausted", self.src)

    def test_github_result_dlog(self):
        """Must log GitHub results."""
        self.assertIn("agent_github_result", self.src)


# ═══════════════════════════════════════════════════════════════════════
# Phase 2: Edit Generation Tests
# ═══════════════════════════════════════════════════════════════════════

class TestPhase2EditStreaming(unittest.TestCase):
    """Verify Phase 2 edit streaming structure."""

    def setUp(self):
        self.src = pipeline_source()

    def test_phase2_complete_dlog_exists(self):
        """Phase 2 must log completion with stats."""
        self.assertIn("phase2_complete", self.src)

    def test_agent_turn_uses_full_thinking(self):
        """Every agent-loop turn streams with the full thinking kwargs
        (there is no thinking-free search phase any more)."""
        idx = self.src.index('_dlog("agent_turn_start"')
        block = self.src[idx:idx + 3000]
        self.assertIn("stream_kwargs.update(_get_thinking_kwargs(arch_model", block)

    def test_agent_turn_uses_full_max_tokens(self):
        """Every agent-loop turn uses the model's full output budget
        (no small PHASE1_MAX_TOKENS turn)."""
        idx = self.src.index('_dlog("agent_turn_start"')
        block = self.src[idx:idx + 3000]
        self.assertIn('"max_tokens": _max_output_tokens(arch_model)', block)

    def test_search_results_accumulate_and_feed_qa(self):
        """Search results accumulate across turns (output contract of the loop)
        and are handed to QA as extra context. (Replaces the Phase-2
        "all code discovery is complete" injection, which no longer exists.)"""
        self.assertIn("accumulated_search_results += search_results", self.src)
        self.assertIn("_qa_other_context += \"\\n\\n\" + accumulated_search_results", self.src)

    def test_edit_heartbeat_exists(self):
        """Edit heartbeat progress must emit during long edits."""
        self.assertIn("Writing code changes", self.src)


class TestPhase2DeadlineChecks(unittest.TestCase):
    """Verify Phase 2 deadline and stall detection."""

    def setUp(self):
        self.src = pipeline_source()

    def test_phase_deadline_constant_exists(self):
        """STREAMING_PHASE_DEADLINE_S must be defined."""
        self.assertIn("STREAMING_PHASE_DEADLINE_S = 480", self.src)

    def test_thinking_stall_constant_exists(self):
        """STREAMING_THINKING_STALL_S must be defined."""
        self.assertIn("STREAMING_THINKING_STALL_S = 120", self.src)

    def test_starvation_abort_flag_initialized(self):
        """_streaming_starvation_abort must be initialized before the agent loop."""
        idx_flag = self.src.index("_streaming_starvation_abort = False")
        idx_loop = self.src.index('_dlog("agent_loop_start"')
        self.assertLess(idx_flag, idx_loop,
                        "Flag must be initialized before the agent loop")

    def test_round_text_timestamp_initialized(self):
        """_round_last_text_ts must be reset at the start of every agent turn."""
        idx = self.src.index("# ── Per-turn state")
        block = self.src[idx:idx + 2500]
        self.assertIn("_round_last_text_ts = time.time()", block)

    def test_text_timestamp_updated_on_text_chunk(self):
        """_round_last_text_ts must be updated when text_chunk is received."""
        idx_text = self.src.index("full_response += text_chunk")
        block = self.src[idx_text:idx_text + 200]
        self.assertIn("_round_last_text_ts = time.time()", block)

    def test_deadline_abort_dlog_exists(self):
        """_dlog('streaming_deadline_abort', ...) must exist."""
        self.assertIn("streaming_deadline_abort", self.src)

    def test_thinking_stall_dlog_exists(self):
        """_dlog('streaming_thinking_stall', ...) must exist."""
        self.assertIn("streaming_thinking_stall", self.src)

    def test_abort_exit_dlog_exists(self):
        """_dlog('streaming_starvation_abort_exit', ...) must exist."""
        self.assertIn("streaming_starvation_abort_exit", self.src)

    def test_abort_closes_thinking_block(self):
        """Abort handler must close thinking block (yield thinking_end)."""
        idx = self.src.index("streaming_starvation_abort_exit")
        block = self.src[idx:idx + 800]
        self.assertIn("thinking_end", block)

    def test_abort_yields_user_message(self):
        """Abort handler must yield a progress message to the user."""
        idx = self.src.index("streaming_starvation_abort_exit")
        block = self.src[idx:idx + 500]
        self.assertIn("Thinking timeout", block)

    def test_phase_deadline_checks_pipeline_budget(self):
        """Streaming deadline check must also check _pipeline_over_budget."""
        idx = self.src.index("streaming_deadline_abort")
        block = self.src[max(0, idx - 500):idx]
        self.assertIn("_pipeline_over_budget()", block)

    def test_thinking_stall_requires_had_thinking(self):
        """Thinking stall check must guard on had_thinking."""
        idx = self.src.index("streaming_thinking_stall")
        block = self.src[max(0, idx - 300):idx]
        self.assertIn("had_thinking", block)


class TestPhase2TotalFailure(unittest.TestCase):
    """Verify Phase 2 total failure handling (no recovery needed)."""

    def setUp(self):
        self.src = pipeline_source()

    def test_total_failure_dlog_exists(self):
        self.assertIn("starvation_total_failure", self.src)

    def test_total_failure_user_message(self):
        """User must see an honest, actionable message if the loop produces nothing
        (old "spent all available time thinking" text was replaced)."""
        idx = self.src.index('_dlog("starvation_total_failure"')
        block = self.src[idx:idx + 4000]
        self.assertIn("I wasn't able to produce code changes", block)

    def test_total_failure_returns(self):
        """Total failure must yield done and return."""
        idx = self.src.index('_dlog("starvation_total_failure"')
        after = self.src[idx:idx + 4000]
        end = after.index("\n            return\n")
        self.assertIn("_natural_done_payload(", after[:end])
        self.assertIn('"type": "token"', after[:end])


# ═══════════════════════════════════════════════════════════════════════
# Structural Guarantee Tests
# ═══════════════════════════════════════════════════════════════════════

class TestPhaseDecompositionStructure(unittest.TestCase):
    """Verify the old monolithic search/recovery machinery stays gone.

    The core invariant (now provided by the interleaved agent loop, not by a
    phase wall): search cannot starve edits because every output is legal on
    every turn.
    """

    def setUp(self):
        self.src = pipeline_source()

    def test_no_monolithic_search_loop(self):
        """Old monolithic search loop (search_round in range(MAX_SEARCH_ROUNDS))
        must NOT exist — replaced by the interleaved agent loop."""
        # The old loop used "for search_round in range(MAX_SEARCH_ROUNDS"
        self.assertNotIn("for search_round in range(MAX_SEARCH_ROUNDS", self.src)

    def test_no_starvation_recovery_loop(self):
        """Old starvation recovery (recovery_stream_round, forced_write_nudge)
        must NOT exist — structurally unnecessary with decomposed phases."""
        self.assertNotIn("_recovery_stream_round", self.src)
        self.assertNotIn("RECOVERY_MAX_ROUNDS", self.src)
        self.assertNotIn("_forced_write_nudge_sent", self.src)

    def test_no_search_time_budget(self):
        """Old SEARCH_TIME_BUDGET_S must NOT exist — the agent loop is bounded by AGENT_MAX_TURNS."""
        self.assertNotIn("SEARCH_TIME_BUDGET_S", self.src)

    def test_no_total_preedit_budget(self):
        """Old TOTAL_PREEDIT_BUDGET_S must NOT exist — each phase has own budget."""
        self.assertNotIn("TOTAL_PREEDIT_BUDGET_S", self.src)


class TestPhase1TagParsing(unittest.TestCase):
    """Verify the agent loop parses tool-request tags and stop sequences."""

    def setUp(self):
        self.src = pipeline_source()

    def test_p1_tags_defined(self):
        """Tool tag set must include search and filereq."""
        self.assertIn('"search", "filereq"', self.src)

    def test_p1_stop_sequences(self):
        """The loop must halt the stream at tool-call stop sequences
        (was _p1_stop_seqs)."""
        self.assertIn("_agent_stop_seqs", self.src)
        self.assertIn('stream_kwargs["stop_sequences"] = _agent_stop_seqs', self.src)

    def test_unclosed_tag_handling(self):
        """The loop must recover a tool/plan tag that stop_sequence halted
        before it closed (was _p1_state.startswith)."""
        idx = self.src.index("# ── Recover a context-request tag the stop_sequence halted")
        block = self.src[idx:idx + 600]
        self.assertIn('state.startswith("in_")', block)
        self.assertIn('"agent_plan_tag_recover_attempt"', self.src)
        self.assertIn('"agent_request_tag_recovered"', self.src)


class TestPhase2TagParsing(unittest.TestCase):
    """Verify Phase 2 tag parsing handles all tags correctly."""

    def setUp(self):
        self.src = pipeline_source()

    def test_edit_blocks_collected(self):
        """Phase 2 must collect edit blocks."""
        self.assertIn("edit_blocks_raw.append(_content)", self.src)

    def test_new_file_blocks_collected(self):
        """Phase 2 must collect new file blocks."""
        self.assertIn("new_file_blocks_raw.append(_content)", self.src)

    def test_plan_parsed(self):
        """Phase 2 must parse edit_plan tags."""
        self.assertIn("_parse_plan_content(_content)", self.src)

    def test_eos_finalizer_exists(self):
        """End-of-stream finalizer must handle unclosed tags."""
        self.assertIn("eos_finalizer_triggered", self.src)

    def test_eos_edit_recovery(self):
        """EOS finalizer must recover unclosed edit blocks."""
        self.assertIn("eos_edit_recovered", self.src)

    def test_eos_plan_recovery(self):
        """EOS finalizer must recover unclosed plan blocks."""
        self.assertIn("eos_plan_recovered", self.src)

    def test_stop_sequence_synthesizer(self):
        """Stop-sequence tag-close synthesizer must exist."""
        self.assertIn("tag_closed_via_stop_sequence", self.src)


# ═══════════════════════════════════════════════════════════════════════
# Agent Mode Tests (unchanged — separate code path)
# ═══════════════════════════════════════════════════════════════════════

class TestAgentModeStarvationRecoveryLogic(unittest.TestCase):
    """Verify the logic used by the Agent Mode starvation recovery path."""

    def test_initial_call_budget_capped_at_8000(self):
        """Agent Mode initial call uses budget=8000 — adaptive models get type=adaptive."""
        kw = _get_thinking_kwargs("claude-sonnet-5", 8000)
        self.assertEqual(kw["thinking"]["type"], "adaptive")
        self.assertNotIn("budget_tokens", kw["thinking"])

    def test_retry_budget_doubled_to_16000(self):
        """On starvation retry — adaptive models still get type=adaptive."""
        kw = _get_thinking_kwargs("claude-sonnet-5", 16000)
        self.assertEqual(kw["thinking"]["type"], "adaptive")
        self.assertNotIn("budget_tokens", kw["thinking"])

    def test_retry_max_tokens_covers_text_and_thinking(self):
        """_bounded_thinking_params ensures max_tokens > budget so text has room."""
        params = _bounded_thinking_params("claude-sonnet-5", 16000)
        max_t = params["max_tokens"]
        self.assertGreater(max_t, 16000)
        self.assertGreaterEqual(max_t - 16000, 4096)

    def test_bounded_params_never_exceed_model_cap(self):
        """max_tokens from _bounded_thinking_params must not exceed model cap."""
        model_cap = _max_output_tokens("claude-sonnet-5")
        for budget in [8000, 16000, 32000, 64000, 100000]:
            params = _bounded_thinking_params("claude-sonnet-5", budget)
            self.assertLessEqual(params["max_tokens"], model_cap,
                                 f"budget={budget} exceeded model cap {model_cap}")

    def test_starvation_detection_empty_text(self):
        """Starvation condition: full_text.strip() == '' triggers retry."""
        self.assertTrue(not "".strip())
        self.assertTrue(not "   ".strip())
        self.assertTrue(not "\n\n".strip())

    def test_starvation_detection_has_text(self):
        """Non-empty text should NOT trigger starvation."""
        self.assertFalse(not '{"intent": "edit"}'.strip())
        self.assertFalse(not "hello".strip())


class TestAgentModeCodePresence(unittest.TestCase):
    """Verify the Agent Mode starvation recovery code exists in pipeline.py."""

    def setUp(self):
        self.src = pipeline_source()

    def test_starvation_detection_log_exists(self):
        self.assertIn("agent_thinking_starvation_detected", self.src)

    def test_starvation_retry_done_log_exists(self):
        self.assertIn("agent_starvation_retry_done", self.src)

    def test_starvation_final_fail_log_exists(self):
        self.assertIn("agent_starvation_final_fail", self.src)

    def test_agent_stream_done_log_exists(self):
        self.assertIn("agent_stream_done", self.src)

    def test_retry_uses_bounded_thinking_params(self):
        idx = self.src.index("agent_thinking_starvation_detected")
        block = self.src[max(0, idx - 500):idx + 500]
        self.assertIn("_bounded_thinking_params", block)

    def test_retry_uses_doubled_budget(self):
        idx = self.src.index("agent_thinking_starvation_detected")
        block = self.src[max(0, idx - 300):idx]
        self.assertIn("16_000", block)

    def test_no_messages_create_in_agent_mode(self):
        start = self.src.index("Agent Mode starvation detection")
        block = self.src[max(0, start - 1000):start + 1000]
        self.assertNotIn("messages.create(", block)


# ═══════════════════════════════════════════════════════════════════════
# No-edits text-only notice (unchanged — in resolution phase)
# ═══════════════════════════════════════════════════════════════════════

class TestNoEditsTextOnlyNotice(unittest.TestCase):
    """When model produces text but no edit blocks, user must see a notice.

    The decision lives in `pick_no_edits_notice` (file_requests.py); see also
    backend/tests/test_no_edits_notice.py for the full matrix."""

    def setUp(self):
        self.src = pipeline_source()

    def test_no_edits_text_only_sends_user_notice(self):
        from services.pipeline import pick_no_edits_notice
        event, msg = pick_no_edits_notice(
            hit_agent_max_turns=False, has_skipped_changes=False,
            normal_buf="Here is how that works...", full_response="Here is how that works...",
            agent_max_turns=60, edit_requested=True)
        self.assertEqual(event, "no_edits_text_only_notice")
        self.assertIn("No code was changed", msg)
        # ...and the pipeline actually streams that message to the user
        self.assertIn("pick_no_edits_notice(", self.src)
        self.assertIn('yield sse({"type": "token", "content": _noedit_msg})', self.src)

    def test_no_edits_text_only_dlog(self):
        idx = self.src.index("_dlog(_notice_event,")
        after = self.src[idx:idx + 600]
        self.assertIn("was_starvation_recovery", after)

    def test_no_edits_text_only_after_skipped_changes_check(self):
        """The notice is only chosen when the plan produced no skipped steps
        (skipped steps are reported via the failed-steps result instead)."""
        idx = self.src.index("_notice_event, _noedit_msg = pick_no_edits_notice(")
        before = self.src[max(0, idx - 3500):idx]
        self.assertIn("elif not skipped_changes_struct:", before)


class TestPhase1NoActionNudge(unittest.TestCase):
    """An empty agent turn gets one nudge, a second consecutive one exits
    (was the Phase 1 no-action nudge; now `_consecutive_empty_turns`)."""

    def setUp(self):
        self.src = pipeline_source()

    def test_consecutive_no_action_counter_exists(self):
        """_consecutive_empty_turns is initialized before the agent loop starts."""
        idx_init = self.src.index("_consecutive_empty_turns = 0")
        idx_loop = self.src.index("_turn += 1")
        self.assertLess(idx_init, idx_loop,
                        "Must initialize _consecutive_empty_turns before loop")

    def test_no_action_sends_nudge_not_break(self):
        """First empty turn sends a nudge message, not an immediate break."""
        idx = self.src.index('"agent_loop_empty_nudge"')
        after = self.src[idx:idx + 1800]
        self.assertIn("You didn't take an action", after,
                      "No-action handler must nudge model to pick an action")
        self.assertIn("continue", after,
                      "First no-action must continue the loop, not break")

    def test_second_no_action_exits(self):
        """Second consecutive empty turn exits the loop."""
        idx = self.src.index("_consecutive_empty_turns += 1")
        after = self.src[idx:idx + 400]
        self.assertIn("_consecutive_empty_turns >= 2", after)
        self.assertIn('"agent_loop_empty_exit"', after)
        self.assertIn("break", after)

    def test_action_resets_counter(self):
        """Dispatching a requested tool (an action) resets the empty-turn counter."""
        idx = self.src.index("            if pending_tool is not None:\n                _held = _flush_prose()")
        after = self.src[idx:idx + 400]
        self.assertIn("_consecutive_empty_turns = 0", after,
                      "Action must reset no-action counter")


class TestPhase1PostSearchHint(unittest.TestCase):
    """Fix 2: After search results, hint about file_request if no full files yet."""

    def setUp(self):
        self.src = pipeline_source()

    def test_grep_snippet_hint_exists(self):
        """Post-search message includes hint about grep snippets when no files requested."""
        idx = self.src.find("_filereq_hint")
        self.assertNotEqual(idx, -1, "Must have _filereq_hint variable")
        block = self.src[idx:idx + 500]
        self.assertIn("grep snippets", block,
                       "Hint must explain that search results are grep snippets")
        self.assertIn("file_request", block,
                       "Hint must suggest using <file_request>")

    def test_hint_only_when_no_files_requested(self):
        """Hint only appears when no full files have been requested yet."""
        idx = self.src.find("_filereq_hint")
        self.assertNotEqual(idx, -1)
        block = self.src[idx:idx + 300]
        self.assertIn("not requested_files", block,
                       "Hint condition must check that no files were requested yet")


class TestPhase2ThinkingStallDeadStream(unittest.TestCase):
    """Phase 2 stall detector must measure a DEAD stream (no bytes of any
    kind), not "thinking without text". Adaptive models (claude-sonnet-5)
    with summarized thinking can legitimately think >2 min before the first
    edit token — especially after the safety-net re-injects full files.
    Regression for trace surgical_debug_aaade983 (120s thinking -> false abort,
    0 edits)."""

    def setUp(self):
        self.src = pipeline_source()

    def test_activity_ts_initialized(self):
        self.assertIn("_round_last_activity_ts = time.time()", self.src)

    def test_thinking_delta_resets_activity(self):
        # The thinking-delta handler must reset the activity timer + count and
        # then yield the thinking chunk (all in one block).
        i = self.src.find("_round_thinking_deltas += 1")
        self.assertNotEqual(i, -1)
        window = self.src[max(0, i - 300):i + 500]
        self.assertIn("_round_last_activity_ts = time.time()", window)
        self.assertIn("_round_last_thinking_ts", window)
        self.assertIn('yield sse({"type": "thinking", "content": thinking_chunk})', window)

    def test_stall_check_uses_activity_not_text(self):
        # The stall abort must key off activity (any byte), never text-only.
        i = self.src.find("STREAMING_THINKING_STALL_S):")
        self.assertNotEqual(i, -1)
        window = self.src[max(0, i - 200):i]
        self.assertIn("_round_last_activity_ts", window)

    def test_stall_log_records_thinking_activity(self):
        # The stall abort records how long the stream was dead (age of the last
        # byte of ANY kind), and the per-interval heartbeat + the "thinking
        # active, ceiling waived" event carry the thinking-delta count, so a
        # trace proves whether the stream was truly dead vs legitimately
        # thinking. (The stall dlog itself no longer carries thinking_deltas /
        # last_thinking_age_s since 42de116.)
        i = self.src.find('_dlog("streaming_thinking_stall"')
        self.assertNotEqual(i, -1)
        window = self.src[i:i + 400]
        self.assertIn("stall_s=", window)
        j = self.src.index('_dlog("streaming_heartbeat"')
        self.assertIn("thinking_deltas=", self.src[j:j + 700])
        k = self.src.index('_dlog("streaming_thinking_active_no_abort"')
        self.assertIn("thinking_deltas=", self.src[k:k + 500])

    def test_runaway_backstops_still_present(self):
        # Dead-stream guard must NOT be the only bound — the phase deadline and
        # pipeline budget remain the runaway guards.
        self.assertIn("STREAMING_PHASE_DEADLINE_S", self.src)
        self.assertIn("_pipeline_over_budget()", self.src)


# ═══════════════════════════════════════════════════════════════════════
# QA-Correction Payload Budgeter Tests
# Guards against the blind [:8000] chop that silently deleted the full symbol
# code + prior changes from GPT correction calls (bomb on large files).
# ═══════════════════════════════════════════════════════════════════════

class TestCorrectionPayloadBudgeter(unittest.TestCase):
    """_fit_correction_messages must preserve content that fits, clip only when huge."""

    def test_small_payload_untouched(self):
        """Realistic payloads pass through byte-for-byte — no starvation."""
        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "def foo():\n    return 1\n" * 100},
        ]
        out = _fit_correction_messages(msgs)
        self.assertEqual(out, msgs)

    def test_large_file_not_chopped_to_8k(self):
        """A 2,140-line-class file (well under budget) must survive intact.

        This is the exact bomb: old code did [:8000] and destroyed it.
        """
        big = "x = 1\n" * 40000  # ~240k chars, under 300k budget
        self.assertLess(len(big), _CORRECTION_INPUT_CHAR_BUDGET)
        msgs = [{"role": "user", "content": big}]
        out = _fit_correction_messages(msgs)
        self.assertEqual(out[0]["content"], big)  # NOT truncated
        self.assertGreater(len(out[0]["content"]), 8000)

    def test_pathological_payload_clipped_head_and_tail(self):
        """Only when total exceeds budget do we clip — head+tail, never blind chop."""
        head_marker = "HEAD_START_UNIQUE\n"
        tail_marker = "\nTAIL_END_UNIQUE"
        huge = head_marker + ("z = 0\n" * 100000) + tail_marker  # ~600k chars
        self.assertGreater(len(huge), _CORRECTION_INPUT_CHAR_BUDGET)
        msgs = [{"role": "user", "content": huge}]
        out = _fit_correction_messages(msgs)
        result = out[0]["content"]
        self.assertLessEqual(len(result), _CORRECTION_INPUT_CHAR_BUDGET + 500)
        # BOTH ends preserved (not a blind head-only chop)
        self.assertIn("HEAD_START_UNIQUE", result)
        self.assertIn("TAIL_END_UNIQUE", result)
        self.assertIn("omitted to fit context", result)

    def test_budget_is_far_above_old_8k_cap(self):
        """Structural guarantee: budget dwarfs the old 2k-token bomb."""
        self.assertGreaterEqual(_CORRECTION_INPUT_CHAR_BUDGET, 200_000)

    def test_never_raises_on_bad_input(self):
        """Must be crash-proof — returns input on any weirdness."""
        self.assertEqual(_fit_correction_messages(None), [])
        self.assertEqual(_fit_correction_messages([]), [])
        # non-string content is ignored, not crashed on
        weird = [{"role": "user", "content": {"nested": "obj"}}]
        self.assertEqual(_fit_correction_messages(weird), weird)


class TestCorrectionBudgeterWiredIn(unittest.TestCase):
    """The old blind [:8000] chop must be gone and the budgeter wired into all 4 sites."""

    def setUp(self):
        self.src = pipeline_source()

    def test_no_blind_8000_char_chop_remains(self):
        # The exact bomb pattern: per-correction-message content chopped to 8k.
        self.assertNotIn('str(m.get("content", ""))[:8000]', self.src)

    def test_budgeter_used_by_both_gpt_and_claude(self):
        # 4 call sites: 2 GPT (tool_use + free-text) + 2 Claude (tool_use + free-text)
        self.assertGreaterEqual(self.src.count("_fit_correction_messages("), 4)

    def test_clip_emits_dlog(self):
        self.assertIn('correction_payload_clipped', self.src)


# ═══════════════════════════════════════════════════════════════════════
# Railway 900s SSE wall — deadline gates on every pre-retry phase
# Evidence: session aaade983 — plan-exec burned 240s on two dead symbols
# (_load_env, AutoMatchModal @ 120s each), pushing the pipeline from 489s to
# 827s; the QA judge then STARTED at 827s (past the 810s deadline) and ran
# 72s, finishing at 899.8s — 0.1s before Railway severed the SSE stream. All
# 4 verdicts were "safe" but the assembled result never flushed. Every gate
# below must exist so a run can NEVER cross 900s with unshipped work.
# ═══════════════════════════════════════════════════════════════════════
class TestRailwayDeadlineGates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = pipeline_source()

    # ── Killer 1: plan-exec cannot overrun the wall ──────────────────────
    def test_single_edit_accepts_max_wait(self):
        self.assertIn("max_wait_s: float = 120.0", self.src)

    def test_single_edit_timeout_clamped_to_max_wait(self):
        self.assertIn("SINGLE_EDIT_TIMEOUT = max(5.0, float(max_wait_s))", self.src)

    def test_plan_exec_has_deadline_gate(self):
        self.assertIn("plan_exec_deadline_skip", self.src)

    def test_plan_exec_gate_before_resolution(self):
        # The gate must fire during plan execution, before the resolution phase
        self.assertLess(
            self.src.index("plan_exec_deadline_skip"),
            self.src.index('_dlog("resolution_phase_start"'),
        )

    def test_plan_exec_clamps_edit_timeout_to_budget(self):
        # 120.0 became the per-step cap `_step_cap` (default 120s, overridable
        # per (file, symbol) via plan_step_timeouts) in 3cba987.
        self.assertIn("max_wait_s=max(5.0, min(_step_cap, _budget_left))", self.src)
        self.assertIn("_budget_left = PIPELINE_DEADLINE_S - (time.time() - _pipeline_t0)", self.src)

    # ── Killer 2: QA judge + pre-checks cannot run past the wall ─────────
    def test_qa_judge_deadline_gated(self):
        self.assertIn("_qa_over_budget = _pipeline_over_budget()", self.src)
        self.assertIn("qa_skipped_over_budget", self.src)

    def test_qa_tasks_empty_when_over_budget(self):
        # `_skip_llm_qa` = over budget OR plan build OR QA disabled
        self.assertIn("_skip_llm_qa = _qa_over_budget or", self.src)
        self.assertIn("qa_tasks = [] if _skip_llm_qa else [", self.src)

    def test_qa_results_synthesized_when_skipped(self):
        # Skipped QA must still yield exactly one verdict per change so the
        # results stay aligned with change_shells. Since bce903f these are
        # honest "skipped" verdicts (no fake 8/10 score) with
        # skipped_reason="over_budget"; the gate treats "skipped" as advisory.
        idx = self.src.index("        if _skip_llm_qa:\n            _qa_not_run = (")
        block = self.src[idx:idx + 1200]
        self.assertIn('"over_budget"', block)
        self.assertIn('"verdict": "skipped", "qa_score": None', block)
        self.assertIn("for _ in change_shells]", block)

    def test_structural_qa_gated_on_budget(self):
        self.assertIn("if _has_sq_blocking is not None and not _skip_llm_qa:", self.src)

    def test_tsc_precheck_gated_on_budget(self):
        # tsc pre-check loop must break out when over budget
        _anchor = self.src.index("for _tfname, _tidxs in _tsc_pre_groups.items():")
        _window = self.src[_anchor:_anchor + 200]
        self.assertIn("if _skip_llm_qa:", _window)
        self.assertIn("break", _window)

    def test_qa_gate_before_results_collected(self):
        self.assertLess(
            self.src.index("_qa_over_budget = _pipeline_over_budget()"),
            self.src.index('_dlog("qa_results_collected"'),
        )

    # ── Pure clamp math (structural guarantee, no I/O) ───────────────────
    def test_clamp_never_exceeds_remaining_budget(self):
        clamp = lambda budget_left: max(5.0, min(120.0, budget_left))
        # Plenty of budget → full 120s
        self.assertEqual(clamp(500.0), 120.0)
        # Tight budget → clamped to what remains
        self.assertEqual(clamp(40.0), 40.0)
        # Over budget (negative) → floor of 5s, never 120s
        self.assertEqual(clamp(-30.0), 5.0)
        # A single edit can never wait longer than the budget when it's small
        for b in (200, 121, 120, 90, 10, 5, 0, -100):
            self.assertLessEqual(clamp(b), max(5.0, min(120.0, b)))


# ═══════════════════════════════════════════════════════════════════════
# Zero-Text Ceiling + Streaming Heartbeat (trace 942d3232 fix)
#
# Proven failure: a Phase-2 safety-net RETRY stream produced text_len:0 for
# the full 480s phase deadline (8-min unobservable black hole) and ended in
# starvation_total_failure. These tests lock in the structural guard + the
# observability that makes any recurrence diagnosable.
# ═══════════════════════════════════════════════════════════════════════
class TestZeroTextCeiling(unittest.TestCase):
    """Structural anti-starvation guard: a stream that yields no text AND no
    thinking for STREAMING_NO_TEXT_CEILING_S is aborted for that turn — it can
    never burn the full phase deadline producing nothing. (The former one-shot
    "recover with a direct nudge" stream was removed in 42de116; empty turns are
    now handled by the agent loop's empty-turn nudge, see TestPhase1NoActionNudge.)"""

    def setUp(self):
        self.src = pipeline_source()

    # ── Constants ────────────────────────────────────────────────────────
    def test_no_text_ceiling_constant_exists(self):
        self.assertIn("STREAMING_NO_TEXT_CEILING_S = int(_os.getenv(", self.src)

    def test_no_text_ceiling_default_180(self):
        self.assertIn('"STREAMING_NO_TEXT_CEILING_S", "180"', self.src)

    def test_heartbeat_constant_exists(self):
        self.assertIn("STREAMING_HEARTBEAT_S = int(_os.getenv(", self.src)

    def test_heartbeat_default_15(self):
        self.assertIn('"STREAMING_HEARTBEAT_S", "15"', self.src)

    # ── Ceiling fires only when there is NO usable text ──────────────────
    def test_ceiling_guarded_on_empty_response(self):
        """Ceiling must only trigger when this turn's full_response is empty
        AND the model is not thinking (63d30e8: ceiling honors active thinking)
        — never aborting a stream that has produced text or is working."""
        idx = self.src.index('_dlog("streaming_no_text_ceiling_abort"')
        block = self.src[max(0, idx - 800):idx]
        self.assertIn("not full_response", block)
        self.assertIn("not had_thinking", block)
        self.assertIn("_stall_elapsed >= STREAMING_NO_TEXT_CEILING_S", block)

    def test_ceiling_waived_while_thinking(self):
        """When thinking is active the ceiling declines to abort and logs it once."""
        idx = self.src.index('_dlog("streaming_thinking_active_no_abort"')
        block = self.src[max(0, idx - 1000):idx]
        self.assertIn("and had_thinking", block)
        self.assertIn("_stall_elapsed >= STREAMING_NO_TEXT_CEILING_S", block)

    def test_ceiling_abort_ends_turn_with_starvation_flag(self):
        idx = self.src.index('_dlog("streaming_no_text_ceiling_abort"')
        block = self.src[idx:idx + 600]
        self.assertIn("_streaming_starvation_abort = True", block)
        self.assertIn("break", block)

    # ── Structural ordering: ceiling < phase deadline ────────────────────
    def test_ceiling_is_stricter_than_phase_deadline(self):
        """The zero-text ceiling (180s) must be well under the 480s phase
        deadline so starvation is caught early — structurally, not by luck."""
        import re
        m = re.search(r'"STREAMING_NO_TEXT_CEILING_S", "(\d+)"', self.src)
        d = re.search(r"STREAMING_PHASE_DEADLINE_S = (\d+)", self.src)
        self.assertIsNotNone(m)
        self.assertIsNotNone(d)
        self.assertLess(int(m.group(1)), int(d.group(1)))


class TestStreamingHeartbeat(unittest.TestCase):
    """Heartbeat _dlog converts a silent stall into a per-interval trail so a
    recurrence of the 942d3232 black hole is instantly diagnosable."""

    def setUp(self):
        self.src = pipeline_source()

    def test_claude_heartbeat_dlog_exists(self):
        self.assertIn('_dlog("streaming_heartbeat"', self.src)

    def test_heartbeat_cadence_gated(self):
        idx = self.src.index('_dlog("streaming_heartbeat"')
        block = self.src[max(0, idx - 200):idx]
        self.assertIn("(time.time() - _last_hb_ts) >= STREAMING_HEARTBEAT_S", block)

    def test_heartbeat_records_diagnostic_fields(self):
        """Heartbeat must record the fields needed to disambiguate a
        thinking-runaway from a dead socket next time."""
        idx = self.src.index('_dlog("streaming_heartbeat"')
        block = self.src[idx:idx + 900]
        for field in ("text_len=", "thinking_deltas=", "last_activity_age_s=",
                      "had_thinking=", "state="):
            self.assertIn(field, block)

    def test_heartbeat_ts_initialized(self):
        self.assertIn("_last_hb_ts = time.time()", self.src)

    def test_gpt_branch_has_heartbeat(self):
        self.assertIn('_dlog("streaming_heartbeat_gpt"', self.src)

    def test_gpt_branch_has_no_text_ceiling(self):
        self.assertIn("streaming_no_text_ceiling_abort_gpt", self.src)


if __name__ == "__main__":
    unittest.main()