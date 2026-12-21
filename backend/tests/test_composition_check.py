"""The last line of defence: never show a change made of code nobody wrote.

If any route hands back a combined symbol holding a block of lines that were
neither in the original symbol nor written by an edit, the change is withheld
with a plain reason. Showing it costs a review and repair rounds and ends in a
blocked card (session 53541a52: 305 s, two failed repairs, a 2/10 for each of
two symbols).
"""
from __future__ import annotations

import json

from services import edit_composition as ec
from services import text_region_promotion
from services.plan_artifact import plain_skip_reason
from test_adjacent_edit_promotion import APP, BELOW, SRC, ship
from test_file_level_edit_composition import apply_card


# ── the rule itself ─────────────────────────────────────────────────────────

def test_code_the_edits_wrote_is_never_foreign():
    original = "function f() {\n  return 1\n}\n"
    written = "function f() {\n  const a = compute()\n  const b = compute()\n  return a + b\n}\n"
    assert not ec.foreign_lines(written, original, [written])


def test_a_block_pasted_in_from_elsewhere_is_foreign():
    original = "function f() {\n  return 1\n}\n"
    stray = "".join(f"  const stray{i} = load{i}()\n" for i in range(12))
    excess = ec.foreign_lines(original + stray, original, ["  return 1\n"])
    assert ec.has_foreign_block(excess)
    assert sum(excess.values()) == 12


def test_a_block_that_appears_twice_is_foreign_the_second_time():
    helper = "".join(f"  const step{i} = run{i}()\n" for i in range(10))
    original = "function f() {\n" + helper + "}\n"
    excess = ec.foreign_lines(original + helper, original, [])
    assert ec.has_foreign_block(excess)


def test_a_few_stray_lines_are_formatting_noise_not_a_block():
    original = "function f() {\n  return 1\n}\n"
    excess = ec.foreign_lines(original + "  const x = 2\n  const y = 3\n", original, [])
    assert sum(excess.values()) == 2 and not ec.has_foreign_block(excess)


def test_braces_and_whitespace_never_count():
    original = "if (a) {\n  go()\n}\n"
    reindented = "if (a) {\n      go()   \n}\n}\n}\n});\n"
    assert not ec.foreign_lines(reindented, original, [])


# ── the same rule inside the pipeline ───────────────────────────────────────

def _stray_block_added_by_promotion(monkeypatch, lines=20):
    real = text_region_promotion.promote_to_text_region_edit

    def promote(**kw):
        symbol, new, ok, reason = real(**kw)
        if ok:
            new += "".join(f"// copied from another part of the file {i}\n" for i in range(lines))
        return symbol, new, ok, reason

    monkeypatch.setattr(text_region_promotion, "promote_to_text_region_edit", promote)


def test_a_change_with_a_stray_block_is_withheld_with_a_plain_reason(monkeypatch):
    _stray_block_added_by_promotion(monkeypatch)
    trace = ship(monkeypatch, [BELOW])
    names = trace.log_names()
    assert "composition_check_failed" in names
    assert trace.reviews == [], "no review should be spent on a change that was withheld"
    skipped = [s for e in trace.cards() for s in json.loads(e["content"]).get("skipped_changes") or []]
    assert [s["reason"] for s in skipped] == ["composition_mismatch"]
    text = plain_skip_reason({"filename": APP, "symbol": skipped[0]["symbol"], "reason": "composition_mismatch"})
    assert "composition_mismatch" not in text and "nothing to apply" in text.lower()


def test_a_few_stray_lines_do_not_withhold_the_change(monkeypatch):
    _stray_block_added_by_promotion(monkeypatch, lines=3)
    trace = ship(monkeypatch, [BELOW])
    assert "composition_check_failed" not in trace.log_names()
    assert trace.reviews


def test_a_long_legitimate_insertion_is_not_mistaken_for_a_stray_block(monkeypatch):
    block = "".join(f"  app.use(handler{i})\n" for i in range(30))
    edit = dict(filename=APP, symbol="buildApp", description="register handlers",
                old_code="  return app\n", new_code=block + "  return app\n")
    trace = ship(monkeypatch, [edit])
    assert "composition_check_failed" not in trace.log_names()
    assert apply_card(trace.final_card(), APP, SRC) == SRC.replace("  return app\n", block + "  return app\n")


# ── companion operations ────────────────────────────────────────────────────

def op(find, replace):
    return {"find": find, "replace": replace}


def test_an_operation_is_dropped_when_an_earlier_one_already_says_it():
    big = op("import a\nimport c\n", "import a\nimport b\nimport c\n")
    small = op("import a\n", "import a\nimport b\n")
    merged, dropped = ec.merge_companion_ops([big], [small])
    assert merged == [big] and dropped == [small]


def test_a_larger_operation_replaces_a_smaller_one_sent_first():
    big = op("import a\nimport c\n", "import a\nimport b\nimport c\n")
    small = op("import a\n", "import a\nimport b\n")
    merged, dropped = ec.merge_companion_ops([small], [big])
    assert merged == [big] and dropped == [small]


def test_exact_duplicates_collapse():
    one = op("x = 1", "x = 2")
    merged, dropped = ec.merge_companion_ops([one], [dict(one)])
    assert merged == [one] and len(dropped) == 1


def test_a_deletion_is_covered_only_by_an_operation_that_also_deletes_that_text():
    removes_b = op("import a\nimport b\n", "import a\n")
    keeps_b = op("import a\nimport b\n", "import a\nimport b\nimport c\n")
    delete_b = op("import b\n", "")
    assert ec.merge_companion_ops([removes_b], [delete_b]) == ([removes_b], [delete_b])
    assert ec.merge_companion_ops([keeps_b], [delete_b]) == ([keeps_b, delete_b], [])


def test_a_replacement_is_covered_only_when_the_new_text_is_already_there():
    big = op("PORT = 3000\nHOST = 'a'\n", "PORT = 8080\nHOST = 'a'\n")
    same = op("PORT = 3000\n", "PORT = 8080\n")
    other = op("PORT = 3000\n", "PORT = 9090\n")
    assert ec.merge_companion_ops([big], [same]) == ([big], [same])
    assert ec.merge_companion_ops([big], [other]) == ([big, other], [])


def test_operations_on_different_text_are_both_kept():
    a, b = op("import a\n", "import a2\n"), op("import z\n", "import z2\n")
    merged, dropped = ec.merge_companion_ops([a], [b])
    assert merged == [a, b] and dropped == []


def test_an_operation_that_changes_the_same_text_differently_is_kept():
    a, b = op("limit = 5\n", "limit = 10\n"), op("limit = 5\n", "limit = 20\n")
    merged, dropped = ec.merge_companion_ops([a], [b])
    assert merged == [a, b] and dropped == []
