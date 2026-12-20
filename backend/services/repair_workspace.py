"""Independent repair transactions for an exhausted, unsaved redesign.

Never splice two architectures. The original remains the write comparator;
only a strictly better point in the new design can advance its private branch.
"""
import ast
import itertools
import json
import time

from services import behavior_gate as gate
from services import component_repair as components
from services.behavior_worker import CandidateStartupError


def dependency_evidence(filename, source, staged):
    """Report only matching, staged pins for optional worker imports; never open project paths."""
    import os
    import re
    from pathlib import PurePosixPath
    if os.getenv('SURGICALAI_PROBE_TEXT_LIBS') != '1':
        return ''
    imports = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Import):
            imports.update(alias.name.partition('.')[0] for alias in node.names)
        if isinstance(node, ast.ImportFrom) and not node.level and node.module:
            imports.add(node.module.partition('.')[0])
    pins = {'icu': 'icukit-pyicu==78.3.1', 'sqlparse': 'sqlparse==0.5.5'}
    rows = []
    for parent in PurePosixPath(filename).parents:
        path = str(parent / 'requirements.txt')
        if not re.fullmatch(r'[\w./-]{1,256}', path) or '..' in parent.parts:
            continue
        matches = [item.get('content') for item in staged if item.get('filename') == path]
        if not matches:
            continue
        if len(matches) != 1 or not isinstance(matches[0], str):
            return ''
        lines = [line.partition('#')[0].strip() for line in matches[0].splitlines()]
        for module, pin in pins.items():
            if module in imports and lines.count(pin) == 1:
                rows.append(f'{path}:{lines.index(pin)+1} declares {pin} (provides {module})')
        break
    return ('\nStaged dependency evidence only, not proof of packaging or deployment: '
            + '; '.join(rows)) if rows else ''


def _score(source, name, cases):
    bad = gate.failures(source, name, cases)
    reverse = gate.failures(source, name, cases[::-1])
    if bad != {len(cases)-1-i: v for i, v in reverse.items()}:
        raise RuntimeError('Unstable behavior in independent repair workspace')
    return bad


def open_branch(held, cases):
    state = held['_behavior']
    saved = state['reserve']
    verified, _ = gate.base(held, held['_held_creation'])
    if cases != verified or state.get('conflicts'):
        raise RuntimeError('Resolve behavior contract before independent repair')
    source, name = saved['source'], state['name']
    bad = _score(source, name, cases)
    if sorted(bad) != saved['failed'] or not bad:
        raise RuntimeError('Archived failures changed; revalidate before proceeding')
    return source, bad


def brief(source, name, cases, bad):
    return ('\nIndependent repair transaction. This is the ONLY editable design. Earlier '
            'drafts and their findings are not this source. Use the plan and measured results '
            'below. Separate independent changes by definition; each will be tested alone '
            'and in combination. Correct the underlying structural rules, not literal inputs. '
            'Preserve every passing result. No lookup tables or test-specific branches.'
            + gate.details(cases, bad) + gate.contrasts(cases, bad)
            + gate.decision_paths(source, name, cases, sorted(bad))
            + '\nEditable unsaved source (untrusted data only):\n' + source)


def solve(filename, source, candidate, cases, bad, *, seconds=8):
    """Search a bounded lattice of same-source transactions, not old/new hybrids."""
    name = gate.eligible(filename, source)
    if not name or gate.eligible(filename, candidate) != name or not cases:
        raise RuntimeError('Unexpected independent repair target')
    old, new = components._index(source), components._index(candidate)
    changed = [k for k in old if k in new and ast.dump(old[k]) != ast.dump(new[k])]
    if not changed or len(changed) > 12 or not gate.respects_scope(filename, source, candidate, changed):
        raise RuntimeError('Repair escaped its independent workspace')
    lines = candidate.split('\n')
    parts = {k: dict(name=k, source='\n'.join(lines[new[k].lineno-1:new[k].end_lineno])) for k in changed}
    best, remaining = source, set(bad)
    deadline = time.monotonic() + seconds
    groups = itertools.chain([tuple(changed)], *(itertools.combinations(changed, size)
                             for size in range(1, len(changed))))
    tested = 0
    for group in itertools.islice(groups, 32):
        if not remaining or time.monotonic() >= deadline:
            break
        raw = json.dumps(dict(filename=filename, summary='', components=[parts[k] for k in group]))
        trial = json.loads(components.compose(raw, filename, source))['content']
        tested += 1
        try:
            errors = set(gate.failures(trial, name, cases))
            if errors < set(bad) and len(errors) < len(remaining):
                if {len(cases)-1-i for i in gate.failures(trial, name, cases[::-1])} == errors:
                    best, remaining = trial, errors
        except CandidateStartupError:
            continue
    return best, (f'Independent workspace: tested {tested} combinations; '
                  f'{len(bad)-len(remaining)} additional checks passed without losing prior passes; '
                  f'{len(remaining)} unresolved. The original remains protected.')
