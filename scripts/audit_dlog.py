#!/usr/bin/env python3
"""Report on debug-log coverage (the _dlog audit behind PR 1L).

Five scans over ``backend/`` (AST only, nothing is imported or executed):

  calls_without_session   _dlog calls that pass no ``session_id``
  silent_state_functions  functions that INSERT/UPDATE/DELETE or call update_task
                          without any log call
  swallowed               except-handlers whose body is only pass/continue/return
  error_events_without_exc  *_error/*_failed/*_fatal events with no exception fields
  fstring_names           event names built with an f-string (not filterable)

Usage:  python scripts/audit_dlog.py [--root backend] [--json]

``backend/tests/test_dlog_guards.py`` imports ``scan`` and fails when the guarded
counts grow past ``backend/tests/data/dlog_audit_baseline.json``.
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
import os
import re
import sys

DLOG_NAMES = {"_dlog", "dlog", "_safe_dlog"}
SKIP_DIRS = {"tests", ".venv", "__pycache__", "node_modules", "scripts"}
DB_NOISE = ("db_open", "db_close", "db_close_after_exception", "db_", "pg_")
EXC_FIELDS = {"exc_type", "error_type", "exception", "traceback", "where", "exc_name"}
MUT_CALLS = {"update_task", "create_task", "insert_task", "insert_tasks", "set_task_status", "delete_task"}
SQL_WRITE = re.compile(r"^\s*(INSERT|UPDATE|DELETE)\b", re.I)

# Modules on the Edit / Build / QA / heal / apply paths.
PLAN_MODULES = [
    "services/pipeline/natural_pipeline.py", "services/build_supervisor.py", "services/plan_artifact.py",
    "services/task_planner.py", "services/build_journal.py", "services/build_receipts.py",
    "services/build_apply.py", "services/build_verification.py", "services/build_final_review.py",
    "services/plan_build_qa.py", "services/serial_edit.py", "services/surgical_editor.py",
    "routers/surgical.py", "routers/chat.py", "services/preflight.py", "services/plan_questions.py",
    "services/checkpoint_recovery.py", "services/text_region_promotion.py", "services/edit_composition.py",
    "services/pipeline/qa.py", "services/pipeline/llm_calls.py", "services/pipeline/snippet_apply.py",
    "debug_events.py", "routers/debug.py",
]


def _call_name(node: ast.Call):
    f = node.func
    return f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)


def _is_dlog(node) -> bool:
    return isinstance(node, ast.Call) and _call_name(node) in DLOG_NAMES


def _parse(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return ast.parse(fh.read())
    except Exception:
        return None


def _py_files(root: str):
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in SKIP_DIRS and not d.startswith(".")]
        for f in fn:
            if f.endswith(".py"):
                yield os.path.join(dp, f)


def scan(root: str = "backend") -> dict:
    calls = without = without_non_db = spread = 0
    fstrings: collections.Counter = collections.Counter()
    for path in _py_files(root):
        tree = _parse(path)
        if tree is None:
            continue
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        for n in ast.walk(tree):
            if not _is_dlog(n):
                continue
            calls += 1
            kws = {k.arg for k in n.keywords}
            event = ""
            if n.args:
                a = n.args[0]
                if isinstance(a, ast.JoinedStr):
                    fstrings[rel] += 1
                elif isinstance(a, ast.Constant) and isinstance(a.value, str):
                    event = a.value
            if None in kws and "session_id" not in kws:
                spread += 1
            elif "session_id" not in kws:
                without += 1
                if not event.startswith(DB_NOISE):
                    without_non_db += 1

    swallowed: collections.Counter = collections.Counter()
    errors: collections.Counter = collections.Counter()
    silent = []
    for rel in PLAN_MODULES:
        tree = _parse(os.path.join(root, rel))
        if tree is None:
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.ExceptHandler):
                if all(isinstance(b, (ast.Pass, ast.Continue)) or (isinstance(b, ast.Return) and b.value is None)
                       for b in n.body):
                    swallowed[rel] += 1
            if _is_dlog(n) and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                ev = n.args[0].value
                kws = {k.arg for k in n.keywords}
                # `**exc_fields(exc)` supplies exc_type/where/cause.
                if any(k.arg is None and isinstance(k.value, ast.Call)
                       and getattr(k.value.func, "id", getattr(k.value.func, "attr", "")) == "exc_fields"
                       for k in n.keywords):
                    kws |= {"exc_type"}
                if ("error" in kws or "err" in kws or ev.endswith(("_error", "_failed", "_fatal", "_exception"))) \
                        and not (kws & EXC_FIELDS):
                    errors[rel] += 1
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if _mutates(n) and not any(_is_dlog(x) for x in ast.walk(n)):
                    silent.append(f"{rel}:{n.name}")
    return {
        "calls_total": calls,
        "calls_without_session": without,
        "calls_without_session_non_db": without_non_db,
        "calls_with_kwargs_spread": spread,
        "silent_state_functions": sorted(silent),
        "swallowed": dict(swallowed),
        "error_events_without_exc": dict(errors),
        "fstring_names": dict(fstrings),
    }


def _mutates(fn) -> bool:
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            nm = _call_name(n)
            if nm in MUT_CALLS:
                return True
            if nm == "execute" and n.args:
                a = n.args[0]
                s = a.value if isinstance(a, ast.Constant) and isinstance(a.value, str) else ""
                if isinstance(a, ast.JoinedStr):
                    s = "".join(v.value for v in a.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
                if SQL_WRITE.match(s or ""):
                    return True
    return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default="backend")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    r = scan(args.root)
    if args.json:
        print(json.dumps(r, indent=2, sort_keys=True))
        return 0
    print(f"_dlog calls: {r['calls_total']}  without session_id: {r['calls_without_session']} "
          f"(non-DB {r['calls_without_session_non_db']})  **kwargs: {r['calls_with_kwargs_spread']}")
    print(f"state-changing functions with no log: {len(r['silent_state_functions'])}")
    print(f"swallowed exceptions (plan modules): {sum(r['swallowed'].values())}  {r['swallowed']}")
    print(f"error events without exc fields:     {sum(r['error_events_without_exc'].values())}  {r['error_events_without_exc']}")
    print(f"f-string event names:                {sum(r['fstring_names'].values())}  {r['fstring_names']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
