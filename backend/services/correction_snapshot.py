"""Atomic snapshot/restore of one change across a QA correction round.

A correction round can mutate several parts of a change at once: the code, the
diff, the file-level companion operations (`_extra_ops`), the bookkeeping that
describes them (`_corr_inserts`, `same_run`) and the element target/replacement.
The earlier rollback restored only `new_code`/`diff`/`qa_result`, so a reverted
round still shipped its companion operations (log f6f979e0). Capture and
restore therefore go through one deep copy of every mutable field.
"""
from __future__ import annotations

import copy
from typing import Optional

SHELL_FIELDS = ("new_code", "diff", "same_run", "_extra_ops", "_corr_inserts", "_tgt", "_repl")


def capture(shell: dict, qa_result: Optional[dict]) -> dict:
    """Deep copy of everything a correction round may change. Missing keys stay missing."""
    return copy.deepcopy({
        "shell": {k: shell[k] for k in SHELL_FIELDS if k in shell},
        "qa_result": qa_result,
        "absent": [k for k in SHELL_FIELDS if k not in shell],
    })


def restore(shell: dict, snap: dict) -> dict:
    """Put `shell` back to the captured state and return the QA result to use.

    The snapshot stays reusable (a later round may restore it again), so values
    are copied out rather than handed over.
    """
    fresh = copy.deepcopy(snap)
    shell.update(fresh["shell"])
    for key in fresh["absent"]:
        shell.pop(key, None)
    return fresh["qa_result"]
