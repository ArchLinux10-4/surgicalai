"""Deploy menu (--status) reflects git state and allow/refuse rules."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MENU_SH = REPO_ROOT / "scripts" / "menu.sh"


def _run_status(cwd: Path, env: dict | None = None) -> str:
    e = {**os.environ, "MENU_SKIP_GH": "1"}
    if env:
        e.update(env)
    menu = cwd / "scripts" / "menu.sh"
    proc = subprocess.run(
        ["bash", str(menu), "--status"],
        cwd=cwd,
        env=e,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc.stdout


def _parse_status(out: str) -> dict[str, str]:
    rows: dict[str, str] = {}
    for line in out.splitlines():
        if ": " not in line:
            continue
        key, _, rest = line.partition(": ")
        rows[key.strip()] = rest.strip()
    return rows


@pytest.fixture
def git_sandbox(tmp_path):
    """Bare origin + clone with desktop/package.json stub."""
    origin = tmp_path / "origin.git"
    clone = tmp_path / "clone"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(origin), str(clone)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=clone, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=clone, check=True)
    (clone / "desktop").mkdir()
    (clone / "desktop" / "package.json").write_text('{"version":"0.1.30"}\n', encoding="utf-8")
    (clone / "README.md").write_text("x\n", encoding="utf-8")
    (clone / "scripts").mkdir(exist_ok=True)
    shutil.copy2(MENU_SH, clone / "scripts" / "menu.sh")
    os.chmod(clone / "scripts" / "menu.sh", 0o755)
    subprocess.run(["git", "add", "."], cwd=clone, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=clone, check=True, capture_output=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=clone, check=True, capture_output=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=clone, check=True, capture_output=True)
    return {"origin": origin, "clone": clone}


def test_bash_n_syntax():
    subprocess.run(["bash", "-n", str(MENU_SH)], check=True)


def test_status_bash_32():
    subprocess.run(["/bin/bash", str(MENU_SH), "--status"], cwd=REPO_ROOT, env={**os.environ, "MENU_SKIP_GH": "1"}, check=True)


def test_in_sync_clean_allows_pull_and_publish(git_sandbox):
    clone = git_sandbox["clone"]
    out = _run_status(clone)
    rows = _parse_status(out)
    assert "In sync" in rows["sync"]
    assert rows["dirty"] == "0"
    assert rows["choice_pull"] == "allow"
    assert rows["choice_publish"] == "allow"


def test_dirty_refuses_pull_and_publish(git_sandbox):
    clone = git_sandbox["clone"]
    (clone / "dirty.txt").write_text("z\n", encoding="utf-8")
    rows = _parse_status(_run_status(clone))
    assert rows["choice_pull"].startswith("refuse")
    assert "Commit or stash" in rows["choice_pull"]
    assert rows["choice_publish"].startswith("refuse")


def test_behind_refuses_publish_allows_pull(git_sandbox):
    clone = git_sandbox["clone"]
    origin = git_sandbox["origin"]
    behind = clone.parent / "behind"
    subprocess.run(["git", "clone", str(origin), str(behind)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=behind, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=behind, check=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "new on github"], cwd=clone, check=True, capture_output=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=clone, check=True, capture_output=True)
    rows = _parse_status(_run_status(behind))
    assert "ahead" in rows["sync"].lower() or "github is" in rows["sync"].lower()
    assert rows["choice_pull"] == "allow"
    assert rows["choice_publish"].startswith("refuse")
    assert "pull-then-publish" in rows["choice_publish"].lower() or "newer" in rows["choice_publish"].lower()


def test_ahead_refuses_publish(git_sandbox):
    clone = git_sandbox["clone"]
    (clone / "README.md").write_text("local\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=clone, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "local"], cwd=clone, check=True, capture_output=True)
    rows = _parse_status(_run_status(clone))
    assert rows["choice_publish"].startswith("refuse")
    assert "ahead" in rows["choice_publish"].lower() or "Push" in rows["choice_publish"]


def test_not_on_main_refuses_pull(git_sandbox):
    clone = git_sandbox["clone"]
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=clone, check=True, capture_output=True)
    rows = _parse_status(_run_status(clone))
    assert rows["choice_pull"].startswith("refuse")
    assert "main" in rows["choice_pull"].lower()


def test_docker_local_allowed_off_main(git_sandbox):
    clone = git_sandbox["clone"]
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=clone, check=True, capture_output=True)
    rows = _parse_status(_run_status(clone))
    assert rows["choice_docker"] == "allow"


def test_unreachable_origin(git_sandbox):
    clone = git_sandbox["clone"]
    subprocess.run(["git", "remote", "set-url", "origin", "/no/such/path.git"], cwd=clone, check=True, capture_output=True)
    rows = _parse_status(_run_status(clone))
    assert rows["choice_pull"].startswith("refuse")
    assert "GitHub could not be reached" in rows["choice_pull"] or "could not be reached" in rows["sync"].lower()


def test_reason_mentions_next_step_when_refused(git_sandbox):
    clone = git_sandbox["clone"]
    (clone / "x").write_text("1\n", encoding="utf-8")
    rows = _parse_status(_run_status(clone))
    assert re.search(r"stash|commit", rows["choice_pull"], re.I)