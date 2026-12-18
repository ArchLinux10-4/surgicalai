"""Read-only release evidence. A transport response is not a remote receipt."""
from __future__ import annotations

import re


def full_sha(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[0-9a-f]{40}', value))


def matching_pulls(repo, state, head='', base=''):
    query = {'state': state}
    if head:
        owner = repo.full_name.split('/')[0]
        query['head'] = f'{owner}:{head}'
    if base:
        query['base'] = base
    # PyGithub paginates during iteration. Apply the display limit *after* filtering.
    for pr in repo.get_pulls(**query):
        if head and pr.head.ref != head:
            continue
        if head:
            source = getattr(pr.head, 'repo', None)
            if not source or not source.full_name:
                raise RuntimeError('Cannot verify the pull request source repository.')
            if source.full_name.casefold() != repo.full_name.casefold():
                continue
        if base and pr.base.ref != base:
            continue
        if state == 'all' or pr.state == state:
            yield pr


def exact_pr(repo, pr, branch, base, sha):
    return (full_sha(sha) and pr.head.sha == sha and pr.head.ref == branch
            and pr.base.ref == base and pr.head.repo and pr.base.repo
            and pr.head.repo.full_name.casefold() == repo.full_name.casefold()
            and pr.base.repo.full_name.casefold() == repo.full_name.casefold())


def open_pull(repo, branch, base='', sha=''):
    found = None
    for pr in matching_pulls(repo, 'open', branch):
        if found is not None or (base and not exact_pr(repo, pr, branch, base, sha)):
            raise RuntimeError('Open PR has a different target or commit, or multiple PRs match. Review before continuing.')
        found = pr
    return found


def remote_tip(repo, branch):
    """Do not treat a 404 as absence: access may have been withdrawn."""
    try:
        ref = repo.get_branch(branch)
        if ref.name == branch and full_sha(ref.commit.sha):
            return ref.commit.sha
    except Exception:
        pass
    return ''


def ensure_pr(repo, branch, base, sha, title, body, draft, check_local):
    """Never replay a create. Read after an uncertain reply and require the same PR."""
    existing = open_pull(repo, branch, base, sha)
    if existing is not None:
        return existing.number
    for closed in matching_pulls(repo, 'closed', branch, base):
        if closed.head.sha == sha:
            raise RuntimeError(f'PR #{closed.number} for this commit is closed. Verify merge history before continuing.')
    if remote_tip(repo, branch) != sha:
        raise RuntimeError('Cannot confirm the exact GitHub branch before PR creation. Check GitHub again.')
    check_local()
    try:
        return repo.create_pull(title=title, body=body, base=base, head=branch, draft=draft).number
    except Exception:
        recovered = open_pull(repo, branch, base, sha)
        if recovered is None:
            raise RuntimeError('PR creation not confirmed. Check GitHub again before retrying.') from None
        return recovered.number


def status(root, user_id, repo, branch, commit):
    from services import git_cli as git
    from services.offline.offline_client import is_offline_mode_enabled

    def result(detail, ok=False):
        return {'ok': ok, 'detail': detail}

    if is_offline_mode_enabled() or not git.git_agent_tools_enabled():
        return result('GitHub checks are unavailable in the current settings.')
    if not root or not branch or not full_sha(commit):
        return result('No complete local branch and commit to check.')

    def current():
        code, text, _ = git._git(root, ['rev-parse', 'HEAD'])
        return code == 0 and text.strip() == commit and git._head_branch(root) == branch

    if not current():
        return result('The local branch or commit changed. Review the current folder.')
    origin = git._origin_url(root)
    owner, name = git._github_coords(root, repo)
    if not owner or not name or git.remote_allowed(origin, user_id, repo):
        return result('Cannot verify the linked repository.')
    try:
        gh, _, _, err = git.open_github_repo(user_id, owner, name)
        if err or not gh or gh.full_name.casefold() != f'{owner}/{name}'.casefold():
            return result('GitHub access could not be verified.')
        tip = remote_tip(gh, branch)
        if not tip:
            return result('Remote branch not confirmed. It may be missing or inaccessible. No changes made.')
        if tip != commit:
            return result(f'GitHub has {tip[:12]}, not {commit[:12]}. Review before continuing.')
        detail = f'Confirmed {branch} at {commit[:12]} on GitHub. '
        try:
            base = gh.default_branch
            if not isinstance(base, str) or not base or (repo.get('default_branch') and repo['default_branch'] != base):
                return result('Cannot verify the intended target branch. Review before continuing.')
            pull = open_pull(gh, branch, base, commit)
            if pull is None:
                detail += 'No open PR for this branch. Merge status not established.'
            elif not exact_pr(gh, pull, branch, base, commit):
                return result('The open PR does not match this commit. Review before continuing.')
            else:
                detail += f'Open PR #{pull.number} → {pull.base.ref}. Not merged.'
        except Exception:
            return result(detail + 'PR status unclear. Review before continuing.')
        if not current() or origin != git._origin_url(root):
            return result('The local candidate changed during verification. Review again.')
        return result(detail, True)
    except Exception:
        return result('GitHub could not be reached or verified. No changes made.')
