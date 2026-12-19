"""gh pr checks NUMBER --watch waits for running checks instead of making the model poll."""
from types import SimpleNamespace as NS

from services import git_cli
from services.git_cli import _gh_checks_watch, classify


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def _repo(states):
    """states: one list of (name, status, conclusion) per poll; the last repeats."""
    calls = {"n": 0}

    def get_commit(sha):
        i = min(calls["n"], len(states) - 1)
        calls["n"] += 1
        runs = [NS(name=n, status=s, conclusion=c) for n, s, c in states[i]]
        return NS(get_check_runs=lambda: runs)

    pr = NS(number=7, head=NS(sha="a" * 40))
    return NS(get_pull=lambda n: pr, get_commit=get_commit), calls


RUN = ("t", "in_progress", None)
OK = ("t", "completed", "success")
BAD = ("t", "completed", "failure")


def _watch(states):
    repo, calls = _repo(states)
    c = Clock()
    return _gh_checks_watch(repo, 7, sleep=c.sleep, clock=c.now), calls["n"], c.t


def test_returns_when_checks_finish():
    text, polls, waited = _watch([[RUN], [RUN], [OK]])
    assert text.startswith("Checks passing (1).") and "Waited 20s" in text
    assert polls == 3 and waited == 20


def test_passing_checks_return_immediately():
    text, polls, waited = _watch([[OK]])
    assert text == "Checks passing (1)." and polls == 1 and waited == 0


def test_failure_returns_immediately():
    text, polls, _ = _watch([[RUN, BAD]])
    assert text.startswith("Checks failing") and polls == 1  # a failure ends the wait at once
    text, polls, _ = _watch([[BAD]])
    assert text.startswith("Checks failing: t (failure)") and polls == 1


def test_long_wait_is_bounded_and_says_to_call_again():
    text, polls, waited = _watch([[RUN]])
    assert waited <= 110 and polls <= 12
    assert "Still not finished" in text and "gh pr checks 7 --watch again" in text
    assert "Do not merge until checks pass" in text


def test_checks_not_registered_yet_are_waited_for():
    text, _, waited = _watch([[], [], [OK]])
    assert text.startswith("Checks passing") and waited == 20


def test_no_checks_ever_is_reported_after_grace():
    text, _, waited = _watch([[]])
    assert "has no checks" in text and waited >= 30


def test_transient_read_failure_after_first_poll_is_tolerated():
    state = {"n": 0}
    pr = NS(number=7, head=NS(sha="a" * 40))

    def get_pull(n):
        state["n"] += 1
        if state["n"] == 2:
            raise RuntimeError("HTTP/2 stream error")
        return pr

    runs = {"n": 0}

    def get_commit(sha):
        runs["n"] += 1
        return NS(get_check_runs=lambda: [NS(name="t", status="in_progress" if runs["n"] < 3 else "completed",
                                             conclusion=None if runs["n"] < 3 else "success")])

    c = Clock()
    text = _gh_checks_watch(NS(get_pull=get_pull, get_commit=get_commit), 7, sleep=c.sleep, clock=c.now)
    assert text.startswith("Checks passing")


def test_first_read_failure_is_raised():
    def boom(n):
        raise RuntimeError("down")
    c = Clock()
    try:
        _gh_checks_watch(NS(get_pull=boom), 7, sleep=c.sleep, clock=c.now)
    except RuntimeError as exc:
        assert "down" in str(exc)
    else:
        raise AssertionError("expected the first failure to surface")


def test_classification():
    kw = dict(root="/tmp", head_branch="b", default_branch="main", allow_default_push=False)
    ok = classify("gh pr checks 7 --watch", **kw)
    assert ok["action"] == "pr_checks" and ok["level"] == "read" and not ok["note"]
    plain = classify("gh pr checks 7", **kw)
    assert plain["action"] == "pr_checks" and plain["level"] == "read"
    assert classify("gh pr view 7 --watch", **kw)["note"]
    assert classify("gh pr merge 7 --merge --watch", **kw)["note"]
    assert classify("gh pr checks --watch", **kw)["note"]


def test_loop_guard_allows_repeated_watch():
    from services.grok_loop_guard import check_repeated_calls
    hist = []
    call = [{"id": "1", "name": "git_cli", "arguments": '{"command":"gh pr checks 7 --watch"}'}]
    assert all(check_repeated_calls(hist, call) is None for _ in range(5))
    plain = [{"id": "1", "name": "git_cli", "arguments": '{"command":"gh pr checks 7"}'}]
    hist = []
    assert [check_repeated_calls(hist, plain) for _ in range(3)][-1]


def test_merge_error_points_to_watch():
    pr = NS(number=7, draft=False, mergeable=True, mergeable_state="clean", merged=False, state="open",
            head=NS(sha="a" * 40), base=NS(ref="main"), html_url="")
    runs = [NS(name="t", status="in_progress", conclusion=None)]
    repo = NS(get_pull=lambda n: pr, get_commit=lambda s: NS(get_check_runs=lambda: runs))
    try:
        git_cli._gh_merge(repo, 7, {})
    except RuntimeError as exc:
        assert "gh pr checks 7 --watch" in str(exc)
    else:
        raise AssertionError("merge must refuse while checks run")
