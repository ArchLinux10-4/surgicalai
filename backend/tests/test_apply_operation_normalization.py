"""PR2 step 3: normalize operations at the apply choke point.

Log f6f979e0: the model sent a 54-character prefix of ChatPanel line 27 as
old_code, and the heal added the full-line replacement as a companion operation.
Applied together (either order) they failed with "Operation 2: expected one
anchor, found 0", so Apply All refused the whole file. ``merge_companion_ops``
keeps the larger operation, which makes already-saved cards apply.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.surgical_editor import apply_change, apply_changes_to_file, normalized_operations  # noqa: E402

LINE27 = ("import { messageTitle, newPastedId, parsePastedBlocks, serializePastedBlocks, shouldPillPaste, "
          "stripPastedMarkers, pastedTotalChars, PASTE_WARN_CHARS, type PastedBlock } from '../lib/pastedBlocks'")
FRAG_OLD = "import { messageTitle, newPastedId, parsePastedBlocks,"
FRAG_NEW = "import { newPastedId, parsePastedBlocks,"
FULL_NEW = LINE27.replace("messageTitle, ", "", 1)
FILE = "import React from 'react'\n" + LINE27 + "\nimport {\n  appendPickedElementsContext,\n} from '../lib/picked'\n"
EXPECTED = FILE.replace(LINE27, FULL_NEW, 1)

PRIMARY = {"find": FRAG_OLD, "replace": FRAG_NEW}
COMPANION = {"find": LINE27, "replace": FULL_NEW}


def change(ops, *, name="ChatPanel.tsx"):
    sym = SimpleNamespace(start_line=2, end_line=2, code=FRAG_OLD, name=name, full_path=name)
    return SimpleNamespace(id="c1", new_code=FRAG_NEW, original_code=FRAG_OLD, symbol=sym,
                           operations=ops, applied=False, description="", diff="")


def test_the_log_case_fails_without_normalization_logic_only_on_raw_apply():
    # D: the heal's full-line operation alone applies and is the expected file.
    assert apply_change(FILE, change([COMPANION])) == EXPECTED


@pytest.mark.parametrize("ops", [[PRIMARY, COMPANION], [COMPANION, PRIMARY]], ids=["primary-first", "companion-first"])
def test_saved_contradictory_card_applies_in_either_order(ops):
    assert normalized_operations(change(ops)) == [COMPANION]
    assert apply_change(FILE, change(ops)) == EXPECTED


def test_independent_operations_are_both_kept():
    text = "import a from 'a'\nimport b from 'b'\n"
    ops = [{"find": "import a from 'a'", "replace": "import A from 'a'"},
           {"find": "import b from 'b'", "replace": "import B from 'b'"}]
    assert normalized_operations(change(ops)) == ops
    assert apply_change(text, change(ops)) == "import A from 'a'\nimport B from 'b'\n"


def test_an_unresolved_overlap_still_fails_atomically():
    text = "alpha beta gamma\n"
    ops = [{"find": "alpha beta", "replace": "X"}, {"find": "beta gamma", "replace": "Y"}]
    with pytest.raises(ValueError, match="Operation 2"):
        apply_change(text, change(ops))


def test_reapplying_an_already_applied_card_is_not_duplicated():
    once = apply_change(FILE, change([PRIMARY, COMPANION]))
    assert once == EXPECTED
    # second time the anchor is gone: the idempotent path or a clean failure, never a duplicate
    try:
        twice = apply_change(once, change([PRIMARY, COMPANION]))
    except ValueError:
        return
    assert twice.count(FULL_NEW) == 1


def test_atomic_flag_follows_the_normalized_count_and_events_carry_ids(monkeypatch):
    import debug_events
    events = []
    monkeypatch.setattr(debug_events, "emit", lambda event, **kw: events.append((event, kw)))

    ok = apply_changes_to_file("ChatPanel.tsx", [change([PRIMARY, COMPANION])], file_content=FILE,
                               session_id="s-1", source="user_apply")
    assert ok.applied_count == 1 and ok.failed_count == 0

    bad = change([{"find": "alpha beta", "replace": "X"}, {"find": "beta gamma", "replace": "Y"}])
    res = apply_changes_to_file("x.txt", [bad], file_content="alpha beta gamma\n", session_id="s-1", source="user_apply")
    assert res.applied_count == 0 and res.failed_changes[0]["atomic_failure"] is True

    failed = [kw for ev, kw in events if ev == "apply_all_change_failed"]
    assert failed and failed[0]["session_id"] == "s-1" and failed[0]["source"] == "user_apply"
    assert failed[0]["atomic"] is True and failed[0]["ops"] == 2 and failed[0]["exc_type"] == "ValueError"
    assert {kw["mode"] for ev, kw in events if ev == "apply_mode"} == {"cloud_session"}
    assert all(kw.get("session_id") == "s-1" for ev, kw in events if ev.startswith("apply_"))


def _real_change(ops):
    from models.schemas import SurgicalChange
    return SurgicalChange(
        id="c1",
        symbol={"name": "ChatPanel.tsx", "full_path": "ChatPanel.tsx", "start_line": 2, "end_line": 2,
                "code": FRAG_OLD, "symbol_type": "variable"},
        original_code=FRAG_OLD, new_code=FRAG_NEW, diff="", description="x", operations=ops,
    )


@pytest.mark.parametrize("ops", [[PRIMARY, COMPANION], [COMPANION, PRIMARY]], ids=["primary-first", "companion-first"])
def test_real_schema_objects_are_normalized_too(ops):
    """Changes parsed from the Apply request hold SurgicalOperation models, not dicts."""
    chg = _real_change(ops)
    assert not isinstance(chg.operations[0], dict)
    assert normalized_operations(chg) == [COMPANION]
    res = apply_changes_to_file("ChatPanel.tsx", [chg], file_content=FILE, session_id="s", source="user_apply")
    assert (res.applied_count, res.failed_count) == (1, 0)
    assert res.modified_content == EXPECTED
