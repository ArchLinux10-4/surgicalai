"""A label never resolves to a symbol it does not name, measured on this repo's own code.

``symbol_match_sim`` builds tens of thousands of labels from every real symbol in the repo (exact
names, phrases, ``file::symbol``, typos, a bare file path, a new name that resembles an existing
one) and knows the right answer for each by construction. The old matcher was wrong 13% of the
time; a bare file path resolved to an unrelated symbol 47% of the time.

The safety property is that a wrong pick is impossible, not rare: an edit with no anchor
replaces the whole symbol it was matched to. Abstaining is always acceptable, so the bars on
recall are about names that are unambiguous.

Run the full report:  ``cd backend && .venv/bin/python tests/symbol_match_sim.py --examples``
"""
from __future__ import annotations

import pytest

from symbol_match_sim import (
    legacy_resolve_for_edit,
    load_corpus,
    make_anchored_cases,
    make_cases,
    new_resolve_for_edit,
    score,
    score_anchored,
)


@pytest.fixture(scope="module")
def corpus():
    files = load_corpus()
    if len(files) < 100:
        pytest.skip("the repo's source files are not available")
    return files


def _matcher():
    from services.pipeline import _fuzzy_find_symbol

    return lambda smap, label, filename="": _fuzzy_find_symbol(smap, label, filename)


def test_a_name_never_resolves_to_the_wrong_symbol(corpus):
    cases = make_cases(corpus[::2])
    assert len(cases) > 20_000
    tallies = score(_matcher(), cases)
    wrong = {kind: t.wrong_examples for kind, t in tallies.items() if t.wrong}
    assert not wrong, wrong


@pytest.mark.parametrize("kind", ["exact_name", "full_path", "case_changed", "style_changed",
                                  "phrase", "phrase_lower", "file_qualified"])
def test_an_unambiguous_name_resolves(corpus, kind):
    # Dotted names sit in few files, so half the corpus can fall under the sample floor.
    files = corpus if kind == "full_path" else corpus[::2]
    t = score(_matcher(), [c for c in make_cases(files) if c.kind == kind])[kind]
    assert t.n >= 100
    assert t.correct / t.n >= 0.995, (kind, t.correct, t.n)


@pytest.mark.parametrize("kind", ["path_only", "new_sibling", "unrelated", "abbrev_ambiguous"])
def test_a_label_that_names_no_symbol_resolves_to_none(corpus, kind):
    t = score(_matcher(), [c for c in make_cases(corpus[::2]) if c.kind == kind])[kind]
    assert t.n >= 100
    assert t.abstain == t.n, t.wrong_examples


def test_an_edit_with_code_resolves_to_the_symbol_that_holds_it(corpus):
    cases = make_anchored_cases(corpus[::3])
    assert len(cases) > 10_000
    tallies = score_anchored(new_resolve_for_edit, cases)
    bad = {k: (t.wrong, t.missed, t.container) for k, t in tallies.items() if t.wrong or t.missed or t.container}
    assert not bad, bad
    assert all(t.correct == t.n for t in tallies.values())


def test_the_new_resolver_is_better_than_the_old_one_on_edits_with_code(corpus):
    """The old resolver only looked at the code when its name guess disagreed with it."""
    cases = make_anchored_cases(corpus[::6])
    old = score_anchored(legacy_resolve_for_edit, cases)
    new = score_anchored(new_resolve_for_edit, cases)
    total = lambda tallies, field: sum(getattr(t, field) for t in tallies.values())
    assert total(new, "correct") > total(old, "correct")
    assert total(new, "wrong") < total(old, "wrong")
    assert total(new, "missed") < total(old, "missed")
