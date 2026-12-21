"""Step 1: a change contained in a sibling is dropped; anything else is kept; composed apply blames one change."""
from types import SimpleNamespace

from models.schemas import SurgicalChange
from services.change_overlap import collapse_contained
from services.emit_simulation import simulate_emit_all

REGION = "def a():\n    return 1\n\ndef b():\n    return 2\n"


def entry(name, start, end, new_code, filename="f.py"):
    return {"filename": filename, "symbol": SimpleNamespace(name=name, start_line=start, end_line=end),
            "edit_data": {"new_code": new_code}}


def test_contained_span_and_code_is_dropped_and_logged():
    logs = []
    region = entry("_text_region_L88_148", 88, 148, REGION)
    inner = entry("b", 121, 148, "def b():\n    return 2")
    out = collapse_contained([region, inner], lambda ev, **k: logs.append((ev, k)), session_id="s")
    assert out == [region]
    assert logs[0][0] == "change_superseded_by_overlap" and logs[0][1]["dropped"] == "b"


def test_contained_span_with_different_code_is_kept():
    region = entry("r", 88, 148, REGION)
    inner = entry("b", 121, 148, "def b():\n    return 999")
    assert collapse_contained([region, inner]) == [region, inner]


def test_partial_overlap_and_disjoint_and_other_files_are_kept():
    a, b = entry("a", 10, 30, "x = 1"), entry("b", 25, 40, "x = 1")
    c = entry("c", 50, 60, "x = 1")
    other = entry("d", 12, 20, "x = 1", filename="g.py")
    assert collapse_contained([a, b, c, other]) == [a, b, c, other]


def _change(cid, old, new, start, end):
    return SurgicalChange(
        id=cid, description="d", diff="", original_code=old, new_code=new,
        operations=[{"find": old, "replace": new}],
        symbol={"name": cid, "symbol_type": "function", "start_line": start, "end_line": end, "code": old})


SRC = "def a():\n    return 1\n\n\ndef b():\n    return 2\n"


def test_composed_apply_passes_for_disjoint_changes():
    ch = [_change("a", "def a():\n    return 1", "def a():\n    return 10", 1, 2),
          _change("b", "def b():\n    return 2", "def b():\n    return 20", 5, 6)]
    assert simulate_emit_all(ch, "f.py", SRC)["ok"]


def test_composed_apply_blames_only_the_change_that_breaks():
    # `dup` rewrites the same lines as `a`; together the later one would silently win
    ch = [_change("a", "def a():\n    return 1", "def a():\n    return 10", 1, 2),
          _change("b", "def b():\n    return 2", "def b():\n    return 20", 5, 6),
          _change("dup", "def a():\n    return 1", "def a():\n    return 11", 1, 2)]
    res = simulate_emit_all(ch, "f.py", SRC)
    assert not res["ok"] and res["failing_id"] == "dup" and res["failing_index"] == 2
    assert "overlaps" in res["reason"]


def test_unknown_span_is_not_treated_as_overlap():
    ch = [_change("a", "def a():\n    return 1", "def a():\n    return 10", 0, 0),
          _change("b", "def b():\n    return 2", "def b():\n    return 20", 0, 0)]
    assert simulate_emit_all(ch, "f.py", SRC)["ok"]


def test_single_change_or_no_text_is_skipped():
    ch = [_change("a", "def a():\n    return 1", "def a():\n    return 10", 1, 2)]
    assert simulate_emit_all(ch, "f.py", SRC)["skipped"]
    assert simulate_emit_all(ch * 2, "f.py", None)["skipped"]


def test_applying_the_duplicate_after_its_container_fails_so_the_card_must_not_offer_it():
    """Recorded behaviour behind the Dismiss and "already in your file" copy (log bd721882, finding 9)."""
    import pytest
    from services.surgical_editor import apply_changes_to_file

    region = _change("region", "def a():\n    return 1\n\n\ndef b():\n    return 2",
                     "def a2():\n    return 10\n\n\ndef b2():\n    return 20", 1, 6)
    dup = _change("dup", "def b():\n    return 2", "def b2():\n    return 20", 5, 6)
    first = apply_changes_to_file(file_path="f.py", changes=[region], file_content=SRC, session_id="", source="t")
    assert first.applied_count == 1
    with pytest.raises(ValueError, match="could not be applied"):
        apply_changes_to_file(file_path="f.py", changes=[dup], file_content=first.modified_content, session_id="", source="t")
