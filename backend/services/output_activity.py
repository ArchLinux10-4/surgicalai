"""Display collected model outputs, not execution or disk-write receipts."""

import json


def output_events(tracker, *, edits=(), files=(), plan=False, translation=None):
    def receipt(kind, label, target=''):
        start = tracker.phase(kind, label, label, target)
        if start:
            end = tracker.end(ok=True)
            yield start
            if end:
                yield end

    for blocks, label, field in ((edits, 'Proposed edit', 'new_code'),
                                 (files, 'Proposed new file', 'content')):
        for raw in blocks:
            try:
                data = json.loads(raw) if isinstance(raw, str) else raw
            except (ValueError, RecursionError):
                continue
            if not isinstance(data, dict) or not isinstance(data.get('filename'), str):
                continue
            if data['filename'].strip() and isinstance(data.get(field), str):
                yield from receipt('proposal', label, data['filename'])
    if plan:
        yield from receipt('plan_output', 'Proposed edit plan')
    if translation is not None:
        for _ in translation.diagram_fences or ():
            yield from receipt('diagram', 'Generated diagram')
        if translation.blocked_reason:
            yield from receipt('blocker', 'Reported a blocker')
