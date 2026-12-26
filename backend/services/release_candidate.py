"""Immutable, single-use publish scope. No GitHub calls or persistent approvals.

The real index must be clean. Stage literal paths in a private index and compare
the actual Git modes and blob IDs with the reviewed bytes *before* committing.
If a filter transforms those bytes, require a separate manual commit/review.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


class CandidateError(RuntimeError):
    pass


DRIFT = "Publish scope changed. Review the branch, files and destination and approve again."


def _git(root, env, *args):
    # The caller also uses its child environment for network calls. Neither
    # staging nor commit hooks need the GitHub authentication extraheader.
    local = {key: value for key, value in env.items()
             if key != 'GIT_CONFIG_COUNT' and not key.startswith(('GIT_CONFIG_VALUE_', 'GIT_CONFIG_KEY_'))}
    try:
        result = subprocess.run(
            [shutil.which('git') or 'git', *args], cwd=root,
            env={**local, 'GIT_OPTIONAL_LOCKS': '0', 'GIT_LITERAL_PATHSPECS': '1',
                 'GIT_NO_REPLACE_OBJECTS': '1'},
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=True,
        )
        return result.stdout.decode('utf-8').removesuffix('\n')
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        raise CandidateError(f'Publish stopped: Git {args[0]} failed. Review local Git status.') from exc


@dataclass(frozen=True, order=True)
class Change:
    path: str
    mode: str
    blob: str
    kind: str = field(default='', compare=False)

    def label(self):
        suffix = ' (executable)' if self.mode == '100755' else ''
        return f'{self.kind}: {ascii(self.path)}{suffix}'


def _changes(root, env, head, secret, maximum):
    raw = _git(root, env, 'status', '--porcelain=v1', '-z', '--no-renames',
               '--untracked-files=all', '--ignore-submodules=none')
    # Recovery copies SurgicalAI writes next to edited files are never part of a release.
    entries = [line for line in raw.split('\0')
               if line and not (line[:2] == '??' and '.surgicalai_backups' in line[3:].split('/')[:-1])]
    # Bound argv and the review card. Never silently truncate the approved set.
    if len(entries) > 256 or len(ascii('\0'.join(entries))) > 24000:
        raise CandidateError('Too many changes to review safely. Split the release into smaller commits.')
    items = []
    for line in entries:
        status, path = line[:2], line[3:]
        if status not in (' M', ' D', '??', ' T'):
            raise CandidateError('Staged, partially staged or conflicted work exists. Review it separately before publishing.')
        if secret(path):
            raise CandidateError('Publish stopped: review secret or local-data paths separately.')
        if status == ' D':
            items.append(Change(path, '000000', '0' * len(head), 'Delete'))
            continue
        file = Path(root, path)
        info = file.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise CandidateError('Review symlinks, submodules or oversized files separately before publishing.')
        with file.open('rb') as fh:
            content = fh.read(maximum + 1)
        if len(content) != info.st_size:
            raise CandidateError(DRIFT)
        blob = hashlib.new('sha256' if len(head) == 64 else 'sha1')
        blob.update(f'blob {len(content)}\0'.encode())
        blob.update(content)
        kind = {'??': 'Add', ' M': 'Modify', ' T': 'Change type'}[status]
        items.append(Change(path, '100755' if info.st_mode & stat.S_IXUSR else '100644', blob.hexdigest(), kind))
    return tuple(sorted(items))


def _identity(root, env):
    directory = Path(_git(root, env, 'rev-parse', '--absolute-git-dir')).resolve()
    if Path(_git(root, env, 'rev-parse', '--show-toplevel')).resolve() != Path(root).resolve():
        raise CandidateError('Open the repository root before publishing.')
    if any((directory / marker).exists() for marker in (
            'MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-apply', 'rebase-merge', 'sequencer')):
        raise CandidateError('Finish the current Git operation before publishing.')
    url = _git(root, env, 'remote', 'get-url', '--all', 'origin')
    if not url or '\n' in url or url != _git(root, env, 'remote', 'get-url', '--push', '--all', 'origin'):
        raise CandidateError('Review the fetch and push destinations for origin before publishing.')
    info = directory.stat()
    return directory, info.st_dev, info.st_ino, url


@dataclass(frozen=True)
class ReleaseCandidate:
    root: str
    identity: tuple = field(repr=False)
    context: tuple = field(repr=False)
    command: str
    source: str
    head: str
    branch: str
    base: str
    changes: tuple[Change, ...]
    secret: Callable[[str], bool] = field(repr=False)
    maximum: int
    _used: object = field(default_factory=threading.Lock, compare=False, repr=False)

    @classmethod
    def capture(cls, root, env, context, command, branch, base, secret, maximum):
        root = os.path.realpath(root)
        for ref in (branch, base):
            if ref.startswith('-') or _git(root, env, 'check-ref-format', '--branch', ref) != ref:
                raise CandidateError('Review the publish branch and base.')
        if branch == base:
            raise CandidateError('Publish requires a separate pull request branch.')
        identity = _identity(root, env)
        source = _git(root, env, 'symbolic-ref', '--short', 'HEAD')
        head = _git(root, env, 'rev-parse', '--verify', 'HEAD^{commit}')
        changes = _changes(root, env, head, secret, maximum)
        result = cls(root, identity, context, command, source, head, branch, base, changes, secret, maximum)
        result.check(env)
        return result

    def summary(self):
        files = '\n'.join(item.label() for item in self.changes)
        return (f'Source: {self.source} at {self.head}. Existing commits will be pushed.\n'
                + ('Approve only if every change below belongs in this release:\n'
                   + files if files else 'No new files. Push the existing commit without re-committing.'))

    def check(self, env, *, switched=False, commit=''):
        if (_identity(self.root, env) != self.identity
                or _git(self.root, env, 'symbolic-ref', '--short', 'HEAD') != (self.branch if switched else self.source)
                or _git(self.root, env, 'rev-parse', '--verify', 'HEAD') != (commit or self.head)
                or _changes(self.root, env, self.head, self.secret, self.maximum) != (() if commit else self.changes)):
            raise CandidateError(DRIFT)
        if not switched and self.source != self.branch:
            if _git(self.root, env, 'for-each-ref', '--format=%(refname)', 'refs/heads/' + self.branch):
                raise CandidateError('Destination branch already exists. Switch and review it separately.')

    @contextmanager
    def writer(self, root, env, context, command, base):
        if (os.path.realpath(root), context, command, base) != (self.root, self.context, self.command, self.base):
            raise CandidateError(DRIFT)
        if not self._used.acquire(blocking=False):
            raise CandidateError('Publish approval already used. Check status before retrying.')
        try:
            import fcntl
        except ImportError as exc:
            raise CandidateError('Cannot lock this worktree for publish.') from exc
        descriptor = os.open(self.identity[0], os.O_RDONLY)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise CandidateError('Cannot lock this worktree. Check for another publish in progress.') from exc
            self.check(env)
            yield
        finally:
            os.close(descriptor)

    def commit(self, env, message):
        self.check(env, switched=True)
        if not self.changes:
            return self.head
        directory = self.identity[0]
        index, lock = directory / 'index', directory / 'index.lock'
        # Reserve the ordinary index against concurrent Git writers. Never
        # restore/reset the worktree or discard pre-existing staged changes.
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            private = Path(tmp, 'index')
            with lock.open('xb'):
                pass
            try:
                self.check(env, switched=True)
                # Preserve Git's racy-clean boundary: a newer index timestamp
                # can make Git skip same-size edits made within one clock tick.
                shutil.copy2(index, private)
                stage = {**env, 'GIT_INDEX_FILE': str(private)}
                _git(self.root, stage, 'add', '--', *(item.path for item in self.changes))
                raw = _git(self.root, stage, 'diff', '--cached', '--raw', '--no-abbrev', '-z',
                           '--no-renames', '--ignore-submodules=none', self.head, '--')
                fields = raw.split('\0')[:-1]
                staged = []
                for header, path in zip(fields[::2], fields[1::2], strict=True):
                    _, mode, _, blob, _ = header.split()
                    staged.append(Change(path, mode, blob))
                if tuple(sorted(staged)) != self.changes:
                    raise CandidateError('Staged bytes or modes differ from approval. Review changes and Git filters.')
                tree = _git(self.root, stage, 'write-tree')
                self.check(env, switched=True)
                _git(self.root, stage, 'commit', '-m', message)
                sha, actual_tree, *parents = _git(self.root, stage, 'log', '-1', '--format=%H %T %P').split()
                if parents != [self.head] or actual_tree != tree or _git(self.root, stage, 'write-tree') != tree:
                    raise CandidateError('Unexpected local commit tree or parent. Inspect Git status before continuing.')
                os.replace(private, index)
            finally:
                lock.unlink(missing_ok=True)
        self.check(env, switched=True, commit=sha)
        return sha
