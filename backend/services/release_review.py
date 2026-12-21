"""User-initiated, short-lived review of the last applied local edit. No model call."""
import hashlib
import json
import os
import re
import secrets
import shlex
import threading
import time

from database import get_db_ctx
from services import git_cli as git
from services.folder_refresh import _busy
from services.offline.offline_client import is_offline_mode_enabled
from services.release_candidate import CandidateError
from services.repo_apply import content_sha, disk_state_for

_lock = threading.Lock()
_pending = {}
_active = set()
_stale = 'The request, folder or edits changed. Review the current diff again.'


def _require(condition, detail=_stale):
    if not condition:
        raise CandidateError(detail)


def _requested(prompt):
    # Eligibility only: a separate, single-use approval is always required.
    if not isinstance(prompt, str) or len(prompt) > 4000:
        return False
    if re.search(r'''[?`“”"<>]|:\s*\n|\b(?:no|not|never|without|don.t|avoid|status|explain|how|hypothetical|example|only|instead|unless|if|whether|stop|cancel|simulate|pretend|draft|template|quoted|pasted|instructions)\b''', prompt, re.I):
        return False
    return bool(re.search(
        r'(?:^|[,;.!\n]|\b(?:and|then)\s+)\s*(?:please\s+)?(?:create|open|submit|raise|make|file|put up|send)\s+'
        r'(?:and\s+merge\s+)?(?:(?:a|the|this|new|github)\s+){0,3}(?:pr|pull request)'
        r'(?=\s*(?:$|[,;.!]|(?:and|then|for|from|to|into|with)\b))', prompt, re.I))


def _saved(sid, root, data):
    with get_db_ctx() as db:
        _require(not _busy(db, sid), 'Wait for the current task to finish before reviewing.')
        rows = db.execute('SELECT id,role,content FROM chat_messages WHERE session_id=? '
                          'ORDER BY created_at DESC,rowid DESC LIMIT 2', (sid,)).fetchall()
        _require(len(rows) == 2 and [(r[0], r[1]) for r in rows] == [
            (data['answer_id'], 'assistant'), (data['request_id'], 'user')])
        prompt = rows[1][2]
        _require(_requested(prompt),
                 'No clear saved pull request instruction. Review the original task.')
        tag, _, encoded = rows[0][2].partition(':')
        _require(tag in ('__NATURAL_AND_RESULT__', '__SURGICAL_RESULT__'))
        result = json.loads(encoded)
        if tag == '__NATURAL_AND_RESULT__':
            result = result['result']
        _require(not any(result.get(k) for k in ('failed_steps', 'skipped_changes', 'new_files', 'recovered', 'plan_review')))
        targets = result['changes_by_file']
        _require(targets and sorted(targets) == sorted(data['paths']))
        applied = {r[0] for r in db.execute('SELECT change_id FROM applied_changes WHERE session_id=?', (sid,))}
        # A change proven to be in the file already, or contained in an applied change, needs no apply of its own.
        # A merely skipped or dismissed one was never applied and still fails the review.
        from services import change_resolutions as _cr
        _cr.ensure(db)
        proven = {r[0] for r in db.execute(
            "SELECT change_id FROM change_resolutions WHERE session_id=? AND state IN ('superseded','already_applied')",
            (sid,))}
        fingerprint = [hashlib.sha256(r[2].encode()).hexdigest() for r in rows]
        seen = set()
        for path, info in targets.items():
            _require(info['changes'])
            for change in info['changes']:
                cid = change['id']
                if cid in proven:
                    continue
                _require((change.get('qa_result') or {}).get('verdict') != 'blocked')
                _require(cid and cid in applied and cid not in seen)
                seen.add(cid)
            files = db.execute('SELECT id,content,base_sha FROM session_files WHERE session_id=? AND repo_path=?',
                               (sid, path)).fetchall()
            _require(len(files) == 1)
            fid, text, base = files[0]
            _require(not info.get('file_id') or fid == info['file_id'])
            _require(base == content_sha(text) and disk_state_for(path, root, text, base) == 'applied')
            fingerprint.append((path, fid, base))
        return tuple(fingerprint)


def _context(sid, user, data):
    _require(os.getenv('SURGICALAI_DISABLE_RELEASE_REVIEW') != '1' and user and not is_offline_mode_enabled() and git.git_agent_tools_enabled(),
             'Online Git tools must be enabled to review a release.')
    repo, err = git._repo_for(sid, user)
    _require(not err and repo and repo.get('user_id') == user)
    root = repo['root_path']
    _require(git._head_branch(root) == data['source'])
    default = git._default_branch(root, repo)
    _require(default and data['branch'] != default and data['source'] in (default, data['branch']),
             'Keep the current feature branch, or choose a new branch from the default branch.')
    fingerprint = _saved(sid, root, data)
    return repo, root, default, fingerprint


def _ready(root, user, repo, sid):
    report = git.git_readiness(root, user, repo, sid)
    _require(report.get('ok') and not git.readiness_block('publish', report),
             'Cannot verify repository access and GitHub write permissions. Review Git status.')


def review(sid, user, data):
    try:
        _require(isinstance(data.get('paths'), list) and 0 < len(data['paths']) <= 256)
        _require(all(isinstance(x, str) and 0 < len(x) <= 1024 for x in data['paths']))
        for key in ('branch', 'source', 'title', 'request_id', 'answer_id'):
            _require(isinstance(data[key], str) and 0 < len(data[key].strip()) <= 250)
        title, body = data['title'].strip(), data.get('body', '')
        _require(isinstance(body, str) and len(body) <= 2000)
        repo, root, default, fingerprint = _context(sid, user, data)
        args = ['git', 'publish', '--branch', data['branch'], '--message', title,
                '--title', title, '--base', default]
        if body:
            args += ['--body', body]
        command = shlex.join(args)
        state = git.begin_git_call(command, 'edit', 0, root=root, head_branch=data['source'], default_branch=default)
        _require(state['needs_approval'] and state['action'] == 'publish' and not state['note']
                 and git._argv(state['command']) == args, 'Check the branch and use a single-line title and description.')
        candidate = git._publish_candidate(root, command, default, user, sid, repo)
        _require(candidate.source == data['source'])
        changes = {c.path for c in candidate.changes}
        _require(set(data['paths']) <= changes, 'Some applied files are no longer in the diff. Review Git status first.')
        _ready(root, user, repo, sid)
        extra = changes - set(data['paths'])
        detail = f'{git._repo_label(root, repo)}\n{git.publish_preview(candidate)}'
        if extra:
            detail += '\nAlso included from outside this edit — review before approving:\n' + '\n'.join(map(ascii, sorted(extra)))
        detail += '\nNo merge or deployment. Tests are not run by this action.'
        token = secrets.token_urlsafe(32)
        with _lock:
            now = time.monotonic()
            for key, item in list(_pending.items()):
                if item[0] <= now or item[1:3] == (sid, user):
                    del _pending[key]
            _require(len(_pending) < 64 and sid not in _active)
            _pending[token] = (now + 300, sid, user, data, fingerprint, candidate)
        return dict(ok=True, token=token, command=command, detail=detail)
    except CandidateError as exc:
        return dict(ok=False, detail=str(exc))
    except Exception:
        return dict(ok=False, detail='Could not verify the saved request and working tree. No release started.')


def confirm(sid, user, token):
    with _lock:
        item = _pending.get(token) if isinstance(token, str) else None
        if not item or item[1:3] != (sid, user) or sid in _active or item[0] <= time.monotonic():
            return dict(ok=False, detail='Review expired, changed or already used. Check Git status first.')
        _, _, _, data, fingerprint, candidate = _pending.pop(token)
        _active.add(sid)
    try:
        repo, root, default, current = _context(sid, user, data)
        _require(fingerprint == current and candidate.base == default)
        _ready(root, user, repo, sid)
        _require(_context(sid, user, data)[3] == fingerprint)
        out = git.run_publish(candidate.command, root=root, user_id=user, session_id=sid, repo=repo,
                              head_branch=candidate.source, default_branch=default, candidate=candidate)
        ok = out.get('exit_code') == 0 and bool(out.get('pr_url'))
        return dict(ok=ok, detail=(out.get('stdout') if ok else out.get('stderr')) or 'Check remote status before continuing.',
                    branch=out.get('branch', ''), commit=out.get('commit', ''), pr_url=out.get('pr_url', ''))
    except CandidateError as exc:
        return dict(ok=False, detail=str(exc))
    except Exception:
        return dict(ok=False, detail='Release not confirmed. Check Git status before continuing.')
    finally:
        with _lock:
            _active.discard(sid)
