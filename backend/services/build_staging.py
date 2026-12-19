"""Run-local proposals. Retention never counts as a write or a successful step."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field

from services.build_verification import _files
from services.plan_artifact import _norm_key, compute_plan_coverage


def _source(files, name):
    rows = [f for f in files if f.get('filename') == name]
    if len(rows) > 1:
        raise RuntimeError(f'Ambiguous staged file: {name}')
    return (rows[0].get('id'), rows[0].get('content')) if rows else None


@dataclass
class Staging:
    entries: dict = field(default_factory=dict)
    keys: set = field(default_factory=set)
    identity: tuple = ()

    def retain(self, parsed, steps, files, check):
        """Retain only fully produced files not named by a diagnostic."""
        if not check.errors or check.unavailable or not check.identity:
            return
        names = {fn for fn, _, _ in _files(parsed)}
        failed = {message.split(':', 1)[0] for message in check.errors}
        # An error outside the proposal has no reliable owning step.
        if not failed or not failed <= names:
            return
        covered = {(s['filename'], s['symbol']) for s in compute_plan_coverage(steps, parsed)['covered']}
        for name, row, created in _files(parsed):
            owners = {(s['filename'], s['symbol']) for s in steps if s['filename'] == name}
            if name in failed or not owners or not owners <= covered or name not in check.candidates:
                continue
            source = _source(files, name)
            if created != (source is None):
                continue
            self.identity = check.identity
            self.keys.update(_norm_key(*key) for key in owners)
            meta = {k: [r for r in parsed.get(k) or [] if r.get('filename') == name]
                    for k in ('plan_created_steps', 'plan_answered_steps')}
            self.entries[name] = (deepcopy(row), created, source, meta)

    def restore(self, parsed, files, identity):
        if identity != self.identity:
            raise RuntimeError('Project or branch changed during repair. Reload before building.')
        fresh = {fn for fn, _, _ in _files(parsed)}
        for name, (row, created, source, meta) in self.entries.items():
            if _source(files, name) != source:
                raise RuntimeError(f'{name} changed during repair. Reload before building.')
            if name in fresh:
                raise RuntimeError(f'Unexpected replacement of staged file {name}. Nothing written.')
            if created:
                parsed.setdefault('new_files', []).append(row)
            else:
                changes = parsed.setdefault('changes_by_file', {})
                if name in changes:
                    raise RuntimeError(f'Ambiguous staged path: {name}')
                changes[name] = row
            for k, value in meta.items():
                parsed.setdefault(k, []).extend(value)
