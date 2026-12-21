"""Prompt injection for shared Plan / Build best-practice blocks."""
import inspect

from routers.chat import (
    _ASK_DIRECTIVE,
    _PLAN_DIRECTIVE,
    _PLAN_FENCE_RETRY,
    _PLAN_JSON_TRAILER,
    _mode_directive,
)
from services.best_practices import (
    BUILD_BEST_PRACTICES,
    PLAN_BEST_PRACTICES,
    PLAN_FENCE_SYMBOL_RULES,
    PLAN_FENCE_SYMBOL_RULES_SHORT,
)
from services.grok_ask_plan_native import build_grok_ask_plan_reinforcement
from services.plan_artifact import plan_build_user_request
PLAN_CAP = 2500
BUILD_CAP = 2500
FENCE_RULES_CAP = 1500


def test_plan_directive_includes_shared_block_once():
    plan = _mode_directive("plan")
    assert PLAN_BEST_PRACTICES in plan
    assert plan.count(PLAN_BEST_PRACTICES) == 1
    assert len(PLAN_BEST_PRACTICES) < PLAN_CAP


def test_plan_preserves_requirements_and_checks_failure_and_handoff():
    plan = _mode_directive("plan")
    for clause in (
        "Keep unaffected requirements", "require confirmation before editing",
        "same check failing before and passing after", "realistic failure or boundary case",
        "match each active requirement", "Reconcile the prose and JSON checklist",
    ):
        assert clause in plan
    for prompt in (_PLAN_JSON_TRAILER, _PLAN_FENCE_RETRY, build_grok_ask_plan_reinforcement("plan")):
        assert '"action":"create"' in prompt


def test_ask_directive_unchanged():
    ask = _mode_directive("ask")
    assert PLAN_BEST_PRACTICES not in ask
    assert PLAN_FENCE_SYMBOL_RULES not in ask
    assert PLAN_FENCE_SYMBOL_RULES_SHORT not in ask
    assert "implementation_plan" not in ask


def test_natural_systems_include_build_rules_once():
    from services.pipeline import (
        NATURAL_SYSTEM,
        _assemble_natural,
        grok_natural_system,
    )

    for text in (
        NATURAL_SYSTEM,
        _assemble_natural("gpt"),
        _assemble_natural("gemini"),
        grok_natural_system(),
    ):
        assert BUILD_BEST_PRACTICES in text
        assert text.count(BUILD_BEST_PRACTICES) == 1
    assert len(BUILD_BEST_PRACTICES) < BUILD_CAP


def test_plan_step_edit_sources_include_build_rules():
    from services.gpt_correction import execute_single_edit_gpt
    from services.grok_correction import execute_single_edit_grok
    from services.pipeline import _execute_single_edit
    from services.pipeline.natural_pipeline import _build_single_edit_prompt

    # The Claude step prompt is built in one shared helper that _execute_single_edit calls.
    assert "_build_single_edit_prompt(" in inspect.getsource(_execute_single_edit)
    for fn in (_build_single_edit_prompt, execute_single_edit_gpt, execute_single_edit_grok):
        assert "BUILD_BEST_PRACTICES" in inspect.getsource(fn)


def test_grok_plan_reinforcement_points_at_best_practices():
    text = build_grok_ask_plan_reinforcement("plan")
    assert "Best practices section rules" in text
    assert PLAN_BEST_PRACTICES not in text


def test_plan_build_user_request_handoff():
    src = inspect.getsource(plan_build_user_request)
    assert "Implement the attached implementation_plan steps exactly." in src
    assert "Follow the plan's Best practices section." in src


def test_plan_directive_structure_unchanged_markers():
    assert "## Overview" in _PLAN_DIRECTIVE
    assert "## Steps" in _PLAN_DIRECTIVE
    assert "implementation_plan" in _PLAN_DIRECTIVE


def test_plan_directive_includes_fence_symbol_rules_once():
    plan = _mode_directive("plan")
    assert PLAN_FENCE_SYMBOL_RULES in plan
    assert plan.count(PLAN_FENCE_SYMBOL_RULES) == 1
    assert plan.count(PLAN_BEST_PRACTICES) == 1
    assert len(PLAN_FENCE_SYMBOL_RULES) < FENCE_RULES_CAP


def test_plan_recency_copies_include_short_fence_symbol_rules():
    assert PLAN_FENCE_SYMBOL_RULES_SHORT in _PLAN_JSON_TRAILER
    assert PLAN_FENCE_SYMBOL_RULES_SHORT in _PLAN_FENCE_RETRY
    grok_plan = build_grok_ask_plan_reinforcement("plan")
    assert PLAN_FENCE_SYMBOL_RULES_SHORT in grok_plan
    grok_ask = build_grok_ask_plan_reinforcement("ask")
    assert PLAN_FENCE_SYMBOL_RULES_SHORT not in grok_ask