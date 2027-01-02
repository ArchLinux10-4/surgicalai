"""The command sandbox, run for real. macOS only."""
from __future__ import annotations

import asyncio
import importlib.util
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import isolation

from services.offline import offline_sandbox

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="sandbox-exec is macOS only")
SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.fixture(scope="module")
def sp():
    return offline_sandbox.profile_module()


@pytest.fixture
def project(tmp_path):
    # tmp_path is inside the per-user temp folder, which is writable, so
    # "outside the project" is checked against the home folder instead.
    root = tmp_path / "project"
    root.mkdir()
    return root.resolve()


def _run(sp, root, script, *, writable=True, ports=(), protect=()):
    temp = sp.make_temp_dir()
    argv = sp.wrap(["/bin/bash", "-c", script], str(root), writable=writable,
                   temp_dir=temp, ports=ports, protect=protect)
    return subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=30,
                          env=sp.sandbox_env(dict(os.environ), temp))


def test_self_test_passes_here(sp):
    assert sp.self_test() == ""


def test_writes_stay_in_the_project(sp, project):
    # The real home: the test HOME is a temp folder, which the sandbox may write.
    escape = Path(isolation.REAL_HOME) / f".sai-sandbox-test-{os.getpid()}"
    done = _run(sp, project, f"echo a > in; echo b > '{escape}'")
    assert (project / "in").exists()
    assert not escape.exists()
    assert "not permitted" in done.stderr


def test_a_read_cannot_write_the_project(sp, project):
    _run(sp, project, "echo a > in", writable=False)
    assert not (project / "in").exists()


def test_git_hooks_and_config_cannot_be_written(sp, project):
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    before = (project / ".git" / "config").read_text()
    _run(sp, project, "echo x > .git/hooks/pre-commit; echo x >> .git/config")
    assert not (project / ".git" / "hooks" / "pre-commit").exists()
    assert (project / ".git" / "config").read_text() == before


def test_network_and_service_ports(sp, project):
    servers = [socket.create_server(("127.0.0.1", 0)) for _ in range(2)]
    ok, blocked = (s.getsockname()[1] for s in servers)
    try:
        done = _run(
            sp, project,
            f"nc -z -G 3 127.0.0.1 {ok} && echo local; nc -z -G 3 127.0.0.1 {blocked} && echo blocked;"
            " curl -s -m 3 https://example.com && echo internet; true",
            ports=[blocked])
    finally:
        for server in servers:
            server.close()
    assert done.stdout.split() == ["local"]


def test_protected_folders_and_other_programs(sp, project, tmp_path):
    secret = tmp_path / "state"
    secret.mkdir()
    (secret / "token").write_text("s3cret")
    done = _run(
        sp, project,
        f"cat '{secret}/token'; osascript -e 'do shell script \"echo ran\"'; open -a TextEdit && echo opened; true",
        protect=[str(secret)])
    assert "s3cret" not in done.stdout
    assert "opened" not in done.stdout


def test_other_apps_sockets_are_out_of_reach(sp, project):
    folder = Path(sp.darwin_temp_dir())
    path = str(folder / f"sai-{os.getpid()}.sock")
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen(1)
    try:
        done = _run(sp, project, f"nc -U -w 2 '{path}' </dev/null && echo reached; true")
    finally:
        server.close()
        os.unlink(path)
    assert "reached" not in done.stdout


def test_home_folder_is_not_a_project(sp):
    assert sp.refusal(str(Path.home()))
    assert sp.refusal("/")
    assert sp.refusal("")


def test_helper_runs_only_inside_the_sandbox(project):
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("folder_helper", SCRIPTS / "macos-folder-helper.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    done = helper.run_sandboxed({
        "argv": ["/bin/bash", "-c", "echo hi; curl -s -m 3 https://example.com; echo rc=$?"],
        "root": str(project), "writable": False,
    })
    assert done["stdout"].startswith("hi\n") and "rc=0" not in done["stdout"]
    refused = helper.run_sandboxed({"argv": ["ls"], "root": str(Path.home())})
    assert refused["status"] == 403
    helper._sandbox_problem = "broken"
    assert "Nothing ran" in helper.run_sandboxed({"argv": ["ls"], "root": str(project)})["error"]


def test_offline_git_commits_after_approval(project, monkeypatch):
    from services.offline import offline_git

    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / "a.txt").write_text("a\n")
    monkeypatch.setattr(offline_sandbox, "protected_dirs", lambda: [])

    async def decide(command, inbox, kind, timeout=None):
        return {"action": "approve", "command": command}

    monkeypatch.setattr(offline_git, "wait_cli_decision", decide)

    def run(command, writes=True):
        async def collect():
            return [e async for e in offline_git.resolve_offline_git(
                command, object(), root=str(project), writes=writes)]
        return asyncio.run(collect())

    assert run("git add a.txt")[0]["type"] == "git_approval_needed"
    assert run('git commit -m "first"')[-1]["counted"]
    log = run("git log --oneline")
    assert [e["type"] for e in log] == ["git_cli", "git_done"]
    assert "first" in log[-1]["note"]


@pytest.mark.parametrize("command", [
    "git push", "git fetch origin", "git pull", "gh pr create", "git -C x status",
    "git reset --hard", "git status; rm -rf x", "git config user.name x",
])
def test_offline_git_refuses(command, project):
    from services.offline import offline_git

    assert offline_git.check(command, str(project), writes=True)["note"]


def test_offline_git_writes_need_edit(project):
    from services.offline import offline_git

    assert offline_git.check("git commit -m x", str(project), writes=False)["note"]
    assert offline_git.check("git status", str(project), writes=False)["level"] == "read"
