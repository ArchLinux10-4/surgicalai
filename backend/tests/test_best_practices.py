"""Prompt injection for shared Plan / Build best-practice blocks."""
import inspect

from routers.chat import _ASK_DIRECTIVE, _PLAN_DIRECTIVE, _mode_directive
from services.best_practices import BUILD_BEST_PRACTICES, PLAN_BEST_PRACTICES
from services.grok_ask_plan_native import build_grok_ask_plan_reinforcement
from services.plan_artifact import plan_build_user_request
PLAN_CAP = 2500
BUILD_CAP = 2500


def test_plan_directive_includes_shared_block_once():
    plan = _mode_directive("plan")
    assert PLAN_BEST_PRACTICES in plan
    assert plan.count(PLAN_BEST_PRACTICES) == 1
    assert len(PLAN_BEST_PRACTICES) < PLAN_CAP


def test_ask_directive_unchanged():
    ask = _mode_directive("ask")
    assert PLAN_BEST_PRACTICES not in ask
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

    for fn in (_execute_single_edit, execute_single_edit_gpt, execute_single_edit_grok):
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