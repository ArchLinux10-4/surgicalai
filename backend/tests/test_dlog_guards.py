"""Guards that keep the debug log from getting weaker.

Baselines are frozen at c30cdd2 in tests/data/dlog_audit_baseline.json. A count may
go down (lower the baseline when it does); it may not go up. Same idea as the
frozen known_failures lists.
"""
import importlib.util
import json
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("audit_dlog", _BACKEND.parent / "scripts" / "audit_dlog.py")
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)

BASE = json.loads((Path(__file__).parent / "data" / "dlog_audit_baseline.json").read_text())
CURRENT = audit.scan(str(_BACKEND))


def _grew(key):
    base, cur = BASE[key], CURRENT[key]
    return {f: (base.get(f, 0), n) for f, n in cur.items() if n > base.get(f, 0)}


def test_no_new_swallowed_exceptions():
    grew = _grew("swallowed")
    assert not grew, (
        f"new `except: pass` handlers (file: (baseline, now)): {grew}. "
        "Use services.log_safe.log_swallowed(site, exc) instead of ignoring the error silently."
    )


def test_no_new_error_events_without_exception_fields():
    grew = _grew("error_events_without_exc")
    assert not grew, (
        f"error/failed events without exc_type or where: {grew}. "
        "Add **services.log_safe.exc_fields(exc)."
    )


def test_no_new_fstring_event_names():
    grew = _grew("fstring_names")
    assert not grew, f"f-string event names cannot be filtered or counted: {grew}. Use a constant name plus fields."


# The event writer's own insert cannot log (it would recurse); its failures are
# counted in debug_events.stats() instead.
CANNOT_LOG = {"debug_events.py:_insert_records"}


def test_no_new_silent_state_changing_functions():
    new = sorted(set(CURRENT["silent_state_functions"]) - set(BASE["silent_state_functions"]) - CANNOT_LOG)
    assert not new, f"state-changing functions without any log call: {new}"
