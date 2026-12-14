"""gh release view / list: read-only, classified strictly, run through the same GitHub path as gh pr."""
from __future__ import annotations

import datetime as dt
import os
import sys
from types import SimpleNamespace

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services import git_cli  # noqa: E402


def _level(command, **kw):
    return git_cli.classify(command, **kw)["level"]


def _note(command, **kw):
    return git_cli.classify(command, **kw)["note"]


def _rel(tag, title="", draft=False, prerelease=False, body="", assets=(), day=14):
    return SimpleNamespace(
        tag_name=tag, title=title, draft=draft, prerelease=prerelease, body=body,
        assets=[SimpleNamespace(name=n, size=s) for n, s in assets],
        published_at=dt.datetime(2026, 12, day, 19, 25), created_at=None,
        target_commitish="main", html_url=f"https://github.com/acme/app/releases/tag/{tag}",
    )


class _FakeRepo:
    def __init__(self, releases):
        self.releases = releases
        self.asked = []

    def get_releases(self):
        return iter(self.releases)

    def get_release(self, tag):
        self.asked.append(tag)
        for r in self.releases:
            if r.tag_name == tag:
                return r
        raise RuntimeError("404 Not Found")

    def get_latest_release(self):
        self.asked.append("<latest>")
        return self.releases[0]


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(git_cli, "_origin_url", lambda root: "https://github.com/acme/app.git")
    monkeypatch.setattr(git_cli, "remote_allowed", lambda *a, **k: None)
    state = {}

    def go(command, repo, token="ghs_secret_token_value", tier="read_only"):
        monkeypatch.setattr(
            git_cli, "open_github_repo",
            lambda *a, **k: (repo, {"permission_tier": tier, "account_login": "acme"}, token, ""),
        )
        state["repo"] = repo
        return git_cli.run_git_cli(
            command, root=str(tmp_path), user_id="u", head_branch="feature", default_branch="main",
            repo={"github_owner": "acme", "github_repo": "app"},
        )

    return go


# --- classification -------------------------------------------------------

def test_release_view_and_list_are_read_level():
    assert _level("gh release view") == "read"
    assert _level("gh release view mac-v0.1.88") == "read"
    assert _level("gh release list") == "read"
    assert _level("gh release list --limit 5") == "read"
    for cmd in ("gh release view v1", "gh release list"):
        assert not _note(cmd)


@pytest.mark.parametrize("command", [
    "gh release create v1",
    "gh release create mac-v9 --notes x",
    "gh release edit v1 --notes x",
    "gh release delete v1",
    "gh release upload v1 file.dmg",
    "gh release download v1",
    "gh release",
    "gh release view v1 --web",
    "gh release view v1 --json tagName",
    "gh release view v1 v2",
    "gh release view --draft",
    "gh release list --state open",
    "gh release list v1",
    "gh release list --limit 0",
    "gh release list --limit 99",
    "gh release list --limit abc",
    "gh release view ../etc/passwd",
    "gh release view a/../b",
    "gh release view -x",
    "gh release view tag;rm",
    "gh release view $(id)",
    "gh release view " + "a" * 101,
])
def test_release_everything_else_is_refused(command):
    assert _note(command), command


def test_release_commands_are_not_writes_in_ask_plan():
    for mode in ("ask", "plan"):
        view = git_cli.begin_git_call("gh release view mac-v1.0.0", mode, 0)
        assert view["run"] and not view["needs_approval"]
        create = git_cli.begin_git_call("gh release create v1", mode, 0)
        assert not create["run"]


def test_existing_gh_surface_is_unchanged():
    assert _level("gh pr list") == "read"
    assert _level("gh pr view 4") == "read"
    assert _level("gh pr create --title T --base main") == "remote"
    assert _level("gh pr merge 12 --merge") == "merge"
    assert _level("gh auth status") == "read"
    for cmd in ("gh repo view", "gh issue list", "gh api /user", "gh auth login", "gh workflow run x"):
        assert "not available" in _note(cmd), cmd


def test_unknown_note_mentions_release_reads():
    assert "gh release view and list" in git_cli.UNKNOWN_NOTE


# --- running --------------------------------------------------------------

def test_view_named_release_shows_notes_assets_and_flags(run):
    repo = _FakeRepo([
        _rel("mac-v0.1.88", "SurgicalAI 0.1.88", body="Agent can run tests.", assets=[("SurgicalAI-0.1.88-arm64.dmg", 123456)]),
    ])
    out = run("gh release view mac-v0.1.88", repo)
    assert out["exit_code"] == 0, out
    text = out["stdout"]
    assert "mac-v0.1.88 SurgicalAI 0.1.88" in text
    assert "draft: False prerelease: False" in text
    assert "SurgicalAI-0.1.88-arm64.dmg (123456 bytes)" in text
    assert "notes: Agent can run tests." in text
    assert repo.asked == ["mac-v0.1.88"]


def test_view_without_tag_asks_for_latest(run):
    repo = _FakeRepo([_rel("stable", "Stable")])
    out = run("gh release view", repo)
    assert out["exit_code"] == 0
    assert repo.asked == ["<latest>"]
    assert "stable Stable" in out["stdout"]


def test_view_reports_missing_notes_and_no_assets(run):
    out = run("gh release view v1", _FakeRepo([_rel("v1", body="")]))
    assert "assets: none" in out["stdout"]
    assert "notes: (none)" in out["stdout"]


def test_long_notes_and_many_assets_are_capped(run):
    assets = [(f"a{i}.bin", i) for i in range(30)]
    out = run("gh release view v1", _FakeRepo([_rel("v1", body="x" * 5000, assets=assets)]))
    text = out["stdout"]
    assert "(notes cut)" in text
    assert text.count("x") < 1600
    assert "a19.bin" in text and "a20.bin" not in text
    assert "and 10 more" in text


def test_view_unknown_tag_is_an_error_not_a_crash(run):
    out = run("gh release view nope", _FakeRepo([_rel("v1")]))
    assert out["exit_code"] == 1
    assert out["stderr"]


def test_list_orders_flags_and_limits(run):
    repo = _FakeRepo([
        _rel("mac-v0.1.88", "SurgicalAI 0.1.88"),
        _rel("mac-v0.1.88-rc", "RC", prerelease=True, day=13),
        _rel("mac-v0.1.87", "SurgicalAI 0.1.87", draft=True, day=12),
    ])
    out = run("gh release list", repo)
    lines = out["stdout"].splitlines()
    assert lines[0].startswith("mac-v0.1.88 SurgicalAI 0.1.88 2026-12-14")
    assert lines[1].endswith("(prerelease)")
    assert lines[2].endswith("(draft)")
    limited = run("gh release list --limit 2", repo)
    assert len(limited["stdout"].splitlines()) == 2


def test_list_with_no_releases(run):
    assert run("gh release list", _FakeRepo([]))["stdout"] == "No releases."


def test_read_only_token_is_enough(run):
    out = run("gh release list", _FakeRepo([_rel("v1")]), tier="read_only")
    assert out["exit_code"] == 0


def test_token_is_redacted_from_output(run):
    token = "ghs_secret_token_value"
    out = run("gh release view v1", _FakeRepo([_rel("v1", body=f"oops {token} leaked")]), token=token)
    assert token not in out["stdout"]


def test_github_error_is_explained_and_redacted(run):
    class Boom(_FakeRepo):
        def get_releases(self):
            raise RuntimeError("boom ghs_secret_token_value")

    out = run("gh release list", Boom([]))
    assert out["exit_code"] == 1
    assert "ghs_secret_token_value" not in out["stderr"]
