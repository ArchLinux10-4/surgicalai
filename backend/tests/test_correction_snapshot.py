"""A reverted QA correction round must restore the whole change, companions included."""
from services import correction_snapshot as cs


def _shell():
    return {
        "new_code": "a", "diff": "d", "same_run": "", "_extra_ops": [{"find": "x", "replace": "y"}],
        "_corr_inserts": [{"names": {"n"}}], "_tgt": "t", "_repl": "r", "symbol": object(),
    }


def test_restore_undoes_companion_ops_and_bookkeeping():
    shell = _shell()
    qa = {"verdict": "blocked"}
    snap = cs.capture(shell, qa)
    shell["new_code"] = "b"
    shell["_extra_ops"].append({"find": "p", "replace": "q"})
    shell["_corr_inserts"].append({"names": set()})
    shell["same_run"] = "note"
    shell["_tgt"] = "t2"
    qa["verdict"] = "pass"
    got = cs.restore(shell, snap)
    assert shell["new_code"] == "a"
    assert shell["_extra_ops"] == [{"find": "x", "replace": "y"}]
    assert shell["_corr_inserts"] == [{"names": {"n"}}]
    assert shell["same_run"] == "" and shell["_tgt"] == "t"
    assert got == {"verdict": "blocked"}


def test_keys_added_by_the_round_are_removed():
    shell = {"new_code": "a", "diff": "d"}
    snap = cs.capture(shell, {})
    shell["_extra_ops"] = [{"find": "1", "replace": "2"}]
    shell["_corr_inserts"] = [{}]
    cs.restore(shell, snap)
    assert "_extra_ops" not in shell and "_corr_inserts" not in shell


def test_snapshot_is_reusable_for_a_second_restore():
    shell = _shell()
    snap = cs.capture(shell, {"a": 1})
    shell["_extra_ops"].clear()
    first = cs.restore(shell, snap)
    first["a"] = 99
    shell["_extra_ops"].clear()
    second = cs.restore(shell, snap)
    assert second == {"a": 1} and shell["_extra_ops"]


def test_snapshot_does_not_alias_live_state():
    shell = _shell()
    snap = cs.capture(shell, {})
    shell["_extra_ops"][0]["find"] = "mutated"
    cs.restore(shell, snap)
    assert shell["_extra_ops"][0]["find"] == "x"
