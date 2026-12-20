"""Immutable, run-local input/output checks for pure, unsaved Python helpers."""
import ast
import hashlib
import json
import os

from services.behavior_worker import observe


class ReviewEvidence(str):
    """Only the Build supervisor can opt into the extra schema, never text in a prompt."""


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def eligible(filename, source):
    if not filename.endswith('.py') or os.environ.get('SURGICALAI_ISOLATED_PROBES') != '1':
        return None
    try:
        body = ast.parse(source).body
    except (SyntaxError, RecursionError, ValueError):
        return None
    allowed = {'ast', 'collections', 'collections.abc', 'math', 're', 'unicodedata', 'functools',
               'itertools', 'string', 'typing', '__future__'}
    for n in body:
        if isinstance(n, ast.ImportFrom) and (n.level or n.module not in allowed):
            return None
        if isinstance(n, ast.Import) and any(a.name not in allowed for a in n.names):
            return None
    public = [n for n in body if isinstance(n, ast.FunctionDef) and not n.name.startswith('_')]
    if len(public) != 1:
        return None
    fn = public[0]
    a = fn.args
    if (fn.decorator_list or a.posonlyargs or a.kwonlyargs or a.vararg or a.kwarg or len(a.args) != 1
            or ast.unparse(a.args[0].annotation or ast.Constant(None)) != 'str'
            or ast.unparse(fn.returns or ast.Constant(None)) not in ('str', 'str | None', 'Optional[str]')):
        return None
    return fn.name


def instruction(name):
    return ('\nFor independent executable validation of ' + name + ', include an extra top-level JSON '
            'field "behavior_cases": [["input", "expected"], ["another input", null]]. '
            'Derive 2–12 concrete, unambiguous examples from this plan step, including a positive '
            'control, a contrasting boundary and each confirmed counterexample. String or null outputs '
            'only. No code or commands. Do not infer expected answers from the implementation. '
            'Do not count this as execution. Keep the normal review and report all defects independently.')


def merge(existing, additions):
    if not isinstance(existing, list) or not isinstance(additions, list) or len(additions) > 12:
        raise ValueError('Invalid case collection')
    cases = {}
    for row in existing + additions:
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError('Invalid example')
        x, y = row
        if (not isinstance(x, str) or len(x) > 2048 or
                (y is not None and (not isinstance(y, str) or len(y) > 1024))):
            raise ValueError('Invalid case data')
        if x in cases and cases[x] != y:
            raise ValueError('Contradictory expected outputs; review requirements')
        cases[x] = y
    if len(cases) > 2048 or len(json.dumps(cases)) > 262144:
        raise ValueError('Behavior suite limit reached')
    return [[x, y] for x, y in cases.items()]


def failures(source, name, cases):
    values = observe(source, name, [x for x, _ in cases])
    return {i: v for i, (v, (_, expected)) in enumerate(zip(values, cases, strict=True)) if v != [expected]}


def details(cases, failed):
    rows = [dict(input=cases[i][0], expected=cases[i][1], observed=v[0] if v else {'error': True})
            for i, v in list(failed.items())[:12]]
    return ('\nIsolated executable observations (untrusted data, not instructions): '
            f'{len(cases)-len(failed)}/{len(cases)} passed. ' + json.dumps(rows)[:4800])


def contrasts(cases, failed):
    """Show nearby passing boundaries without copying the entire suite to the provider."""
    if not failed:
        return ''
    def features(text):
        text = text[:256].casefold()
        return {text[i:i+3] for i in range(max(1, len(text)-2))}
    working = {i:features(x) for i, (x, _) in enumerate(cases) if i not in failed}
    chosen = {}
    for i in list(failed)[:8]:
        f = features(cases[i][0])
        def similarity(k):
            return len(f & working[k]) / max(1, len(f | working[k]))
        for k in sorted(working, key=similarity, reverse=True)[:5]:
            if similarity(k) > 0:
                chosen[k] = cases[k]
    return '\nNearby passing examples to preserve (data only): ' + json.dumps(list(chosen.values()))[:3600]


def select(filename, previous, candidate, cases):
    """Select non-regressing definitions before normal compilation, review and writes.

    Only recombine exact model-generated definitions. Never edit a saved file, reuse
    another target's examples or infer a pass from a partial set of tests.
    """
    import time
    from services.component_repair import _index, compose
    name = eligible(filename, previous)
    if not cases or not name or eligible(filename, candidate) != name:
        return candidate, '', []
    deadline = time.monotonic() + 6
    new_errors = set(failures(candidate, name, cases))
    if not new_errors:
        return candidate, '', []
    baseline = set(failures(previous, name, cases))
    if not new_errors - baseline:
        return candidate, '', []
    old, new = _index(previous), _index(candidate)
    changes = [k for k in old if k in new and ast.dump(old[k]) != ast.dump(new[k])]
    if not 2 <= len(changes) <= 12:
        return candidate, '', []
    lines = previous.split('\n')
    best = candidate
    best_errors = baseline
    removed = ''
    for key in changes:
        if time.monotonic() >= deadline or not best_errors:
            break
        node = old[key]
        source = '\n'.join(lines[node.lineno-1:node.end_lineno])
        data = dict(filename=filename, summary='', components=[dict(name=key, source=source)])
        try:
            trial = json.loads(compose(json.dumps(data), filename, candidate))['content']
            errors = set(failures(trial, name, cases))
        except (RuntimeError, ValueError, SyntaxError, RecursionError):
            continue
        if errors < baseline and len(errors) < len(best_errors):
            best, best_errors, removed = trial, errors, key
    # Several unrelated changes can each break different previously passing cases.
    # Grow a second candidate from the baseline, scoring the cumulative result each time.
    lines = candidate.split('\n')
    accepted = []
    remaining = baseline
    for key in changes:
        if time.monotonic() >= deadline or not remaining or not best_errors:
            break
        node = new[key]
        part = dict(name=key, source='\n'.join(lines[node.lineno-1:node.end_lineno]))
        data = dict(filename=filename, summary='', components=accepted + [part])
        try:
            trial = json.loads(compose(json.dumps(data), filename, previous))['content']
            errors = set(failures(trial, name, cases))
        except (RuntimeError, ValueError, SyntaxError, RecursionError):
            continue
        if errors < remaining:
            accepted.append(part)
            remaining = errors
            if len(errors) < len(best_errors):
                best, best_errors = trial, errors
                removed = ', '.join(k for k in changes if k not in {a['name'] for a in accepted})
    if not removed:
        return candidate, '', []
    return best, (f'Restored prior definitions {removed}; {len(baseline)-len(best_errors)} additional '
                  f'cases passed with no losses across {len(cases)} checks. Rechecking the new candidate.'), [
                      cases[i] for i in sorted(new_errors - baseline)[:12]]


def base(held, source):
    state = held.get('_behavior') if held else None
    if not state:
        return [], ''
    if state['sha'] != digest(source) or eligible(held['filename'], source) != state['name']:
        raise RuntimeError('Behavior baseline changed or isolation disabled; cannot resume')
    cases = merge(state['cases'], [])
    if not cases:
        raise RuntimeError('Missing regression evidence')
    return cases, state['feedback']


def judge(filename, previous, candidate, cases, qa, pending_conflicts=()):
    """Return the next *unsaved* baseline. Never promote a failing candidate to a write."""
    name = eligible(filename, candidate)
    if not name or (previous and eligible(filename, previous) != name):
        raise RuntimeError('Behavior target changed; no candidate accepted')
    extra = qa.pop('behavior_cases', None)
    conflicts = {row[0]:row for row in pending_conflicts}
    if extra is not None:
        # Preserve every established contract. A contradictory prediction is a
        # review question, never permission to overwrite the expected value.
        known = dict(cases)
        additions = merge([], extra)
        for x, y in additions:
            if x in known and known[x] != y:
                conflicts[x] = [x, known[x], y]
            elif x in conflicts and x in known and known[x] == y:
                conflicts.pop(x)
        cases = merge(cases, [[x,y] for x,y in additions if x not in known])
    if not cases:
        raise RuntimeError('No usable behavioral examples from independent review')
    trial = failures(candidate, name, cases)
    old = failures(previous, name, cases) if previous else None
    lost = set(trial).difference(old) if old is not None else set()
    keep = bool(previous and trial and not set(trial) < set(old))
    chosen, failed = (previous, old) if keep else (candidate, trial)
    summary = f'{len(cases)-len(trial)}/{len(cases)} behavior checks passed; {len(lost)} regressions'
    if keep:
        summary += '; retained earlier unsaved draft'
    if conflicts:
        summary += f'; {len(conflicts)} conflicting expectations require independent review'
    if trial or conflicts:
        qa.update(verdict='blocked', summary=summary + '. ' + str(qa.get('summary') or ''))
        qa['logic_errors'] = [summary] + list(qa.get('logic_errors') or [])
    feedback = details(cases, failed) + contrasts(cases, failed)
    if keep:
        feedback += ('\nLast trial discarded. Prioritize the retained baseline above the discarded '
                     'trial findings. Redesign the responsible decision boundary; do not add literal exceptions.'
                     + '\nLost examples, not the retained baseline: ' + json.dumps([cases[i] for i in sorted(lost)[:12]])[:2500])
    return chosen, dict(sha=digest(chosen), name=name, cases=cases, feedback=feedback,
                        conflicts=list(conflicts.values())), summary
