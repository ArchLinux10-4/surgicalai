# Handoff: trustworthy tests and CI (as of 2027-01-02)

Plan: [trustworthy_tests_and_ci.plan.md](trustworthy_tests_and_ci.plan.md). Approved by Patryk, who asked to start building.

## State
- Step 1 is done: PR [#437](https://github.com/ArchLinux10-4/surgicalai/pull/437), branch `test/safe-strict-runs`. CI passed. Not merged.
- Next is step 2 (every test on `macos-15` with a `ci-ok` job). If #437 is still open, branch from `test/safe-strict-runs`.

## How Patryk wants this done
- The product that matters is the Mac DMG app, not the Vercel/Railway version.
- Run only tests related to the change. Let GitHub's runners do the full suite.
- No app code changes in test PRs. Verify any bug against current `main` with the real code first (see the plan's rules). App fixes get their own PR.
- Do not merge or publish without being asked.
- Offline mode: never download large models for testing.

## Changes from the plan made during step 1
- No `pytest-socket`. `backend/tests/isolation.py` does the network guard, so `verify-open-folder-mac.sh` and `refactor_gate.sh` need no new plugin.
- `pytest-randomly` moved to step 2.
- Tests where the app probes Ollama are marked `@pytest.mark.ollama_down`.

## Last full local run
macOS, Python 3.13, from `backend/`:

```bash
python -m pytest -p no:randomly tests ../tests --ignore=../tests/test_test_exec_gate_pr85.py
```

5175 passed, 19 failed, 6 skipped, about 10 minutes. All 19 also fail on `main` at `911a415`. None has been confirmed as an app bug.

- `../tests/test_agent_starvation.py::TestRailwayDeadlineGates::test_plan_exec_clamps_edit_timeout_to_budget`
- `../tests/test_qa_bug_trio.py::TestBug3PartialSuccess::test_gate_in_source`
- `../tests/test_qa_score_fixes.py::TestFix1PlanGrouping::test_effective_plan_used_in_loop`
- `tests/test_architect_disconnect_checkpoint.py::test_checkpoint_emission_wired_into_turn_loop_before_tool_dispatch`
- `tests/test_claude_ask_plan_native_tool_confusion.py::test_undeclared_native_tool_use_gets_error_result_not_identical_retry`
- `tests/test_dlog_guards.py::test_no_new_error_events_without_exception_fields`
- `tests/test_dlog_guards.py::test_no_new_swallowed_exceptions`
- `tests/test_folder_refresh.py::test_race_after_first_read[proposal]`
- `tests/test_grok_correction_fallback.py::test_gpt_fallback_call_sites_are_all_still_present_and_unchanged`
- `tests/test_grok_stream_empty_choices.py::test_no_remaining_unguarded_choices_index_in_streaming_loops`
- `tests/test_js_syntax_baseline.py::test_js_syntax_baseline_no_new_false_positives`
- `tests/test_mcp_client.py::test_prompts_match_the_pre_mcp_output_when_mcp_is_off`
- `tests/test_model_roles.py::test_no_model_literals_outside_config`
- `tests/test_no_silent_model_clipping.py::test_every_large_slice_is_listed`
- `tests/test_plan_execute_disconnect_checkpoint.py::test_checkpoint_wired_before_risky_edit_call_in_plan_execution_loop`
- `tests/test_plan_step_live.py::test_step_stream_uses_are_guarded`
- `tests/test_prompt_engineer_usage.py::test_no_paid_rewrite_without_a_session` (passes when its file runs alone; probably order-dependent, unconfirmed)
- `tests/test_prompt_snapshots.py::test_repo_and_local_text`
- `tests/test_ws_approval_disconnect.py::test_closing_the_socket_stops_the_wait`

`tests/test_test_exec_gate_pr85.py` fails at collection (`KeyError: '_assemble_patched_file_map'`) and aborts the whole run unless ignored.

## Unverified leads for step 4
From a search-based audit; read each one before acting.
- Root `tests/`: many asserts check source text, and several files `exec` extracted source instead of importing it.
- `backend/tests/test_change_set.py` and `test_preview_proposal.py` swallow `ALTER TABLE` errors in fixtures.
- `test_usage_meter.py::test_metering_never_raises_on_garbage_snapshot` checks no outcome.
- `approvalContrast.test.ts` and `chatRenderCost.test.ts` are source-text guards.
