"""The block an executor reports when its edit was cut off at the output limit.

A plan step that needs more text than one reply can hold comes back with
``finish_reason=length`` (or ``stop_reason=max_tokens``) and no closed
``<surgical_edit>`` block. Before, that read as "the model wrote nothing" and the step was
held. It is the same situation as a step the editor declines as one block ("this needs
several separate edits"): the work is too big for one block. The Build already splits a
declined step into single-place edits, so a cut-off step is reported in the same shape and
takes the same path. Only the one Build call site asks for it (``report_truncation=True``);
every other caller still gets ``None``.
"""
from __future__ import annotations

import json

TRUNCATION_REASON = (
    "No edit applied. The edit for this step was cut off at the output limit before it was "
    "complete. This change requires separate edits, each small enough to finish, one place at a time."
)


def truncated_step_refusal(filename: str, symbol_name: str) -> str:
    """A refusal block (``parse_plan_step_refusal`` reads it) for a cut-off executor reply."""
    return json.dumps({
        "filename": filename, "symbol": symbol_name,
        "description": TRUNCATION_REASON, "new_code": "",
    })
