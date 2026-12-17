"""Domain guides: conditional injection must not touch unmatched prompts."""
from __future__ import annotations

import re

from services.domain_guides import GUIDES, domain_guides_block, select_guides
from services.domain_guides.registry import Guide
from services.pipeline.prompts import NATURAL_SYSTEM


def test_release_intent_and_non_release_prose():
    for msg in ('Create PR. Merge to Main. Bump the version up.', 'open a pull request',
                'deploy to staging', 'commit and push', 'give me the Mac publish script',
                'merge it into main', 'bump version', 'release notes only; do not publish'):
        assert 'release_engineering' in [g.id for g in select_guides(message=msg)], msg
    for msg in ('version of Python', 'fix the main menu', 'merge two arrays',
                '```deploy to staging```', 'update the publish button', 'review `git push`'):
        assert 'release_engineering' not in [g.id for g in select_guides(message=msg)], msg


def test_registry_has_frontend_ux_and_unique_ids():
    ids = [g.id for g in GUIDES]
    assert "frontend_ux" in ids
    assert len(ids) == len(set(ids))
    for g in GUIDES:
        assert isinstance(g, Guide)
        assert g.body.strip()
        assert len(g.body) < 1500


def test_ordinary_coding_request_injects_nothing():
    for msg in (
        "fix the null pointer in the API handler",
        "add a unit test for parse_body",
        "why does git push fail",
        "run pytest",
        "update the button click handler",
        "fix failing test in tests/ui/test_login.py",
        "why is the ui test flaky",
        "run the UI tests",
        "update the readme layout section",
        "the guid column is null",
        "add a ui_kit import",
    ):
        assert select_guides(message=msg) == []
        assert domain_guides_block(message=msg) == ""


def test_tsx_path_alone_does_not_inject_frontend_guide():
    """A bugfix in a .tsx file is not a redesign ask."""
    paths = ["frontend/src/components/ChatPanel.tsx"]
    assert select_guides(message="fix the crash in ChatPanel", paths=paths) == []
    assert domain_guides_block(message="fix the crash in ChatPanel", paths=paths) == ""


def test_ux_ui_requests_select_frontend_guide():
    samples = (
        "improve the UX of the plan search control",
        "redesign the settings modal UI",
        "update the GUI for the chat header",
        "update the UI.",
        "the ui is confusing",
        "make the UX clearer for the Plans tab",
        "polish the visual design of the sidebar",
        "change the appearance of the send button",
    )
    for msg in samples:
        picked = select_guides(message=msg)
        assert [g.id for g in picked] == ["frontend_ux"], msg
        block = domain_guides_block(message=msg)
        assert "## Frontend UX / UI" in block
        assert "Match the existing design system" in block


def test_code_fence_with_ui_word_does_not_fire():
    msg = (
        "explain this snippet\n"
        "```\n"
        "const label = 'UI design'\n"
        "```\n"
    )
    assert select_guides(message=msg) == []


def test_natural_system_does_not_embed_domain_guides():
    assert "Frontend UX / UI" not in NATURAL_SYSTEM
    assert "domain_guides" not in NATURAL_SYSTEM
    for g in GUIDES:
        assert g.body not in NATURAL_SYSTEM


def test_kill_switch_off(monkeypatch):
    monkeypatch.setattr(
        "database.get_setting",
        lambda key, default="": "off" if key == "domain_guides" else default,
    )
    assert domain_guides_block(message="redesign the UI") == ""


def test_match_modes_for_future_guides():
    """Registry contract: path-only and AND/OR modes work without firing frontend_ux."""
    path_guide = Guide(
        id="t_paths",
        title="T",
        body="paths only",
        match="paths",
        message_patterns=(),
        path_globs=("backend/**",),
    )
    and_guide = Guide(
        id="t_and",
        title="T",
        body="and",
        match="message_and_paths",
        message_patterns=(re.compile(r"\bsecurity\b", re.I),),
        path_globs=("**/auth/**",),
    )
    from services.domain_guides import match as match_mod
    monkey_guides = (path_guide, and_guide)
    original = match_mod.GUIDES
    try:
        match_mod.GUIDES = monkey_guides
        assert [g.id for g in select_guides(message="", paths=["backend/a.py"])] == ["t_paths"]
        assert select_guides(message="security review", paths=[]) == []
        assert [g.id for g in select_guides(
            message="security review", paths=["src/auth/login.py"],
        )] == ["t_and"]
    finally:
        match_mod.GUIDES = original


def test_specialist_intents_and_composition(monkeypatch):
    cases = {
        'release_engineering': ['Merge #378', 'Deploy the backend to production', 'Push my changes to GitHub'],
        'database_integrity': ['Backfill existing accounts and drop the legacy column',
                               'refactor the database migration', 'change the database schema design'],
        'security_access_control': ['Allow managers to export their organization’s invoices', 'Change SSO permissions'],
        'api_reliability': ['Retry failed payment webhooks without charging twice', 'design a REST endpoint for uploads'],
    }
    for key, prompts in cases.items():
        for prompt in prompts:
            assert key in {g.id for g in select_guides(message=prompt)}, prompt
    msg = 'Add a Stripe webhook that updates customer subscriptions in Supabase.'
    picked = select_guides(message=msg)
    assert {g.id for g in picked} == set(cases) - {'release_engineering'}
    assert len(domain_guides_block(message=msg)) < 2400
    for text in ['Merge two lists', 'Push the button', 'change the color of the login button',
                 'Explain `Merge #378`', '```\nBackfill accounts with a webhook\n```']:
        assert not select_guides(message=text), text
    monkeypatch.setattr('database.get_setting', lambda *args: 'off')
    assert not domain_guides_block(message=msg)
