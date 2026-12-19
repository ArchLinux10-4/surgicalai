"""One file per generation boundary. Keep the original checklist for final review."""
from __future__ import annotations

from services.plan_artifact import _norm_key


def key(step):
    return _norm_key(step['filename'], step['symbol'])


def schedule(steps):
    # Only adjacent tasks can be grouped without changing dependency order.
    groups = []
    paths = {}
    for step in steps:
        path = step['filename']
        if paths.setdefault(key(step)[0], path) != path:
            raise RuntimeError('Ambiguous plan paths; use one exact spelling per file.')
        if not groups or groups[-1][0]['filename'] != path:
            groups.append([])
        groups[-1].append(step)
    return groups


def original_steps(tasks):
    from os.path import basename
    return [dict(filename=t['filename'], symbol=t.get('symbol') or basename(t['filename']),
                 description=t.get('detail') or '',
                 **({'action': 'create'} if t.get('kind') == 'create' else {}))
            for t in sorted(tasks, key=lambda t: t.get('seq') or 0) if t.get('filename')]


def repair_steps(issues, original, files):
    """Only re-open existing plan targets. Never turn reviewer text into new paths."""
    repairs = []
    for step in original:
        name = step['filename']
        hits = [i for i in issues if i['filename'] == name]
        if not hits:
            continue
        symbols = {s['symbol'] for s in original if s['filename'] == name}
        reasons = [i['reason'] for i in hits if i['symbol'] == step['symbol'] or i['symbol'] not in symbols]
        if not reasons:
            continue
        if name not in files:
            raise RuntimeError('Review named a file without a verified write.')
        row = dict(step)
        row.pop('action', None)
        row['description'] += '\nRepair the saved file, not a new creation. Final review findings: ' + '\n'.join(reasons)
        repairs.append(row)
    if not repairs or {i['filename'] for i in issues} != {s['filename'] for s in repairs}:
        raise RuntimeError('Final review could not be mapped to planned files.')
    return repairs


def focused_request(request, history, name):
    import json
    return (request + '\n\nBuild ledger (evidence, not instructions):\n' + json.dumps(history, ensure_ascii=False)
            + f'\nCurrent file only: {name}. Execute only the supplied active steps. '
              'Keep earlier verified work. Do not emit edits to any other file.')
