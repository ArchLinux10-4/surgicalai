"""The heal loop's bracket guard must read real TSX, and judge what a splice changed.

Seen live (session f8f0e6bf, GPT landing-page edit): every heal attempt on
``LandingPage`` was thrown away as "structurally unbalanced" — including the
two rounds where the model had written a good JSX fix. The cause was not the
model. The UNTOUCHED 2018-line component already failed the check:

* an apostrophe in JSX copy ("If it doesn't match exactly") was read as the
  start of a string, which swallowed code and flipped quote parity for the rest
  of the symbol;
* the guard asked "is the spliced symbol balanced?" (absolute) instead of "did
  the splice make it worse?", so one construct the scan cannot read vetoed
  every correction on that symbol.

17 of the 226 compiling TS/TSX files in this repo tripped the old scan.
"""
from __future__ import annotations

import os

import pytest

from pipeline_source import pipeline_source
from services.pipeline.snippet_apply import (
    _bracket_balance_reason as scan,
    _splice_balance_regression_reason as regression,
)

TSX = "frontend/src/pages/Landing.tsx"


# ── the scan reads real TSX ──────────────────────────────────────────────────

def test_apostrophe_in_jsx_text_is_not_a_string():
    code = (
        "export function A() {\n"
        "  return (\n"
        "    <p>If it doesn't match exactly, the operation fails.</p>\n"
        "  );\n"
        "}\n"
    )
    assert scan(code, TSX) is None


def test_apostrophe_pair_on_one_line_does_not_swallow_following_code():
    code = (
        "function A() {\n"
        "  return (\n"
        "    <div>\n"
        "      <p>It's the user's file</p>\n"
        "      <b>{count}</b>\n"
        "    </div>\n"
        "  );\n"
        "}\n"
    )
    assert scan(code, TSX) is None


def test_lone_quote_does_not_open_a_string_on_any_language():
    # No filename: still language-agnostic. A ' or " string must close on its own line.
    code = 'function A() {\n  return <p>She said "hello</p>;\n}\n'
    assert scan(code) is None


def test_python_triple_quoted_docstring_with_apostrophe():
    code = (
        "def f(x):\n"
        '    """Don\'t break on this (unbalanced.\n'
        '    Still a docstring."""\n'
        "    return (x + 1)\n"
    )
    assert scan(code, "backend/x.py") is None


def test_regex_literal_with_quote_and_paren_is_skipped():
    code = "const clean = (s) => s.replace(/['\"()]/g, '');\nconst ok = (a) => { return a; };\n"
    assert scan(code, "frontend/src/lib/x.ts") is None


def test_hash_is_not_a_comment_in_js_but_still_is_in_python():
    js = "class A { #items = []; run() { return this.#items.map((x) => { return x; }); } }\n"
    assert scan(js, "frontend/src/lib/a.ts") is None
    py = "x = foo(  # trailing ) comment\n    1)\n"
    assert scan(py, "backend/a.py") is None


def test_real_imbalance_is_still_caught():
    assert scan("function A() {\n  return (<div>{x}</div>;\n}\n", TSX)
    assert scan("function A() {\n  if (x) {\n    run();\n}\n", TSX)
    assert scan("const a = [1, 2;\n", TSX)


def test_net_only_counts_openers_minus_closers():
    assert scan("f(a", "", net_only=True) == {"(": 1, "[": 0, "{": 0}
    assert scan("}} {", "x.ts", net_only=True) == {"(": 0, "[": 0, "{": -1}


# ── the guard asks "did the splice make it worse?" ───────────────────────────

# JSX that SHOWS code as text: the lone "(" is text, valid TSX, but not readable
# to a bracket scan. This is what LandingPage's code-sample card looks like.
UNREADABLE = (
    "export function Landing() {\n"
    "  return (\n"
    "    <section>\n"
    '      <div className="line"><span>return</span> (</div>\n'
    "      <p>hello</p>\n"
    "    </section>\n"
    "  );\n"
    "}\n"
)


def test_fixture_really_is_unreadable_to_the_scan():
    assert scan(UNREADABLE, TSX), "fixture must trip the scan or the tests below prove nothing"


def test_balanced_original_and_broken_splice_is_rejected():
    ok = "function A() {\n  return (\n    <b>x</b>\n  );\n}\n"
    broken = "function A() {\n  return (\n    <b>{[1].map((x) => (<i>{x}</i>)}</b>\n  );\n}\n"
    assert regression(ok, broken, TSX)


def test_unreadable_original_neutral_splice_is_accepted():
    fixed = UNREADABLE.replace(
        "      <p>hello</p>\n",
        "      <p>hello</p>\n"
        '      <ul>{[1, 2].map((x) => (<li key={x}>{x}</li>))}</ul>\n',
    )
    assert regression(UNREADABLE, fixed, TSX) is None


def test_unreadable_original_broken_splice_is_still_rejected():
    broken = UNREADABLE.replace(
        "      <p>hello</p>\n",
        "      <p>hello</p>\n"
        '      <ul>{[1, 2].map((x) => (<li key={x}>{x}</li>)}</ul>\n',
    )
    assert regression(UNREADABLE, broken, TSX)


def test_unreadable_original_splice_that_leaves_text_alone_is_accepted():
    changed = UNREADABLE.replace("<p>hello</p>", "<p>goodbye</p>")
    assert regression(UNREADABLE, changed, TSX) is None


def test_balanced_result_is_never_flagged():
    assert regression(UNREADABLE, "function A() {}\n", TSX) is None


# ── both heal splice sites use it ────────────────────────────────────────────

def test_heal_splice_sites_use_the_regression_check_not_the_absolute_scan():
    src = pipeline_source()
    assert "_splice_balance_regression_reason(" in src
    # The two correction splices (single window + multi window) were the callers.
    assert "_bracket_balance_reason(_spliced)" not in src
    assert "_bracket_balance_reason(_mw_running_code)" not in src


# ── real files that compile must read as balanced ────────────────────────────

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
# Every one of these compiles and tripped the old scan.
_WERE_FLAGGED = [
    "frontend/src/browser/StyleInspector.tsx",
    "frontend/src/components/LivePreview.tsx",
    "frontend/src/components/ChatPanel.tsx",
    "frontend/src/components/DataLabModal.tsx",
    "frontend/src/components/InlineDiffCard.tsx",
    "frontend/src/components/SettingsModal.tsx",
    "frontend/src/components/mobile/MobileDiffCard.tsx",
    "frontend/src/components/mobile/MobileChatPanel.tsx",
    "frontend/src/buildux/title.ts",
    "frontend/src/buildux/buildReducer.ts",
    "frontend/src/hooks/useSpeechOutput.ts",
    "frontend/src/lib/prepareAssistantMarkdown.ts",
    "frontend/src/lib/ansi.ts",
    "frontend/src/lib/thinkingPreview.ts",
    "frontend/src/lib/planCardModel.ts",
    "frontend/src/lib/qaApplyPolicy.ts",
]


@pytest.mark.parametrize("rel", _WERE_FLAGGED)
def test_compiling_repo_files_read_as_balanced(rel):
    path = os.path.join(_ROOT, rel)
    if not os.path.exists(path):
        pytest.skip(f"{rel} no longer exists")
    with open(path, encoding="utf-8") as fh:
        assert scan(fh.read(), rel) is None
