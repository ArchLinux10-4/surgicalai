"""Sandbox for everything an offline model runs on this Mac.

``run_local`` goes through the Mac helper. Processes and git run from the backend,
so they are only offered when the backend itself is on macOS (not in Docker).
The profile and its self-test live in ``sandbox_profile.py``, shared with the helper.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import urllib.request
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[2]
_modules: dict = {}
_self_test: list = []


def profile_module():
    """The shared module: ``scripts/`` in a checkout, ``helper/`` in the Mac app."""
    if "profile" not in _modules:
        for folder in ("scripts", "helper"):
            path = _BACKEND.parent / folder / "sandbox_profile.py"
            if path.is_file():
                spec = importlib.util.spec_from_file_location("sandbox_profile", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                _modules["profile"] = module
                break
    return _modules.get("profile")


def backend_problem() -> str:
    """"" when the backend can sandbox a command itself. Tested once."""
    module = profile_module()
    if module is None:
        return "The command sandbox is missing."
    if not _self_test:
        _self_test.append(module.self_test())
    return _self_test[0]


def helper_ready() -> bool:
    """True when the running helper has sandboxed exec and it passed its test."""
    from services.local_exec import _helper_base
    try:
        with urllib.request.urlopen(_helper_base() + "/health?sandbox=1", timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8")).get("sandbox") is True
    except Exception:
        return False


def blocked_ports() -> list:
    from services.browser_agent.policy import blocked_local_ports
    return sorted(blocked_local_ports())


def protected_dirs() -> list:
    """SurgicalAI's own data, wherever this install keeps it."""
    from database import DB_DIR
    from services.local_exec import _token_path
    return [str(DB_DIR), str(_token_path().parent)]


def wrap_process(argv: list, root: str):
    """``(argv, extra_env)`` for a sandboxed process, or ValueError."""
    module = profile_module()
    problem = backend_problem() or module.refusal(root)
    if problem:
        raise ValueError("Nothing ran. " + problem)
    temp = module.make_temp_dir()
    wrapped = module.wrap(
        argv, root, writable=True, temp_dir=temp,
        ports=blocked_ports(), protect=protected_dirs())
    return wrapped, module.sandbox_env({}, temp)


def run_git(argv: list, root: str, *, writable: bool, env: dict) -> tuple:
    """``(exit_code, stdout, stderr)`` for one sandboxed git command."""
    from services.git_cli import _run_argv
    module = profile_module()
    problem = backend_problem() or module.refusal(root)
    if problem:
        return 1, "", "Nothing ran. " + problem
    temp = module.make_temp_dir()
    try:
        wrapped = module.wrap(
            argv, root, writable=writable, temp_dir=temp,
            ports=blocked_ports(), protect=protected_dirs())
        return _run_argv(wrapped, root, module.sandbox_env(env, temp), 120)
    finally:
        shutil.rmtree(temp, ignore_errors=True)
