"""Guidance, question detection and QA inputs for proposals that are not on disk."""
from __future__ import annotations

from types import SimpleNamespace

from services import pipeline
from services.edit_intent import _QUESTION_LEAD_RE
from services.environment_context import _preview_lines


def test_preview_guidance_only_with_a_dev_script(tmp_path):
    assert _preview_lines(str(tmp_path)) == []
    (tmp_path / "package.json").write_text('{"scripts": {"dev": "vite"}}')
    assert "Preview changes" in _preview_lines(str(tmp_path))[0]


def test_status_questions_are_questions():
    for text in ("do I need to apply first?", "has this been applied", "will this change the default?"):
        assert _QUESTION_LEAD_RE.match(text), text
    assert not _QUESTION_LEAD_RE.match("add a variant to the hero")


def test_history_says_proposed_not_applied():
    text = pipeline._clean_history_content(
        '__NATURAL_AND_RESULT__:{"text": "Done.", "result": {"changes_by_file": '
        '{"a.js": {"changes": [{"symbol": {"name": "App"}}]}}}}')
    assert "[Proposed changes to: a.js::App]" in text and "Applied changes" not in text


def test_qa_gets_companion_diffs_and_constants():
    def shell(name, filename, diff, content=""):
        return {"symbol": SimpleNamespace(name=name), "filename": filename, "diff": diff, "file_content": content, "same_run": ""}
    content = "export const HERO_VARIANTS = [\n  'a',\n  'b',\n]\nexport function Hero() {}\n"
    shells = [shell("Hero", "Hero.jsx", "+  return HERO_VARIANTS[1]", content),
              shell("App", "App.jsx", "+  <Hero variant='b' />"),
              shell("Other", "Hero.jsx", "+  same_file_sibling()")]
    got = pipeline.companion_context(shells[0], shells, 10_000)
    assert "<Hero variant='b' />" in got and "  'b',\n]" in got and "same_file_sibling" not in got
    assert "NOT SHOWN" in pipeline.companion_context(shells[0], shells, 10)
