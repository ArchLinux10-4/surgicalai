"""Leaf modules import in isolation (facade never runs); production importers still see the facade."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from pipeline_source import is_split

_BACKEND = Path(__file__).resolve().parents[1]
_PKG = _BACKEND / "services" / "pipeline"
_MAP = _BACKEND.parent / "scripts" / "refactor" / "module_map.json"
_TOOLS_SNAP = Path(__file__).resolve().parent / "data" / "agentic_tools_v2_names.json"
_ORDER = json.loads(_MAP.read_text())["order"]

# Stub the parent package so `services.pipeline.__init__` (the facade) does NOT run.
# Without this, importing any leaf first imports every leaf and the test proves nothing.
_LEAF_CODE = """
import importlib, sys, types
pkg = types.ModuleType("services.pipeline")
pkg.__path__ = [{path!r}]
sys.modules["services.pipeline"] = pkg
importlib.import_module("services.pipeline.{mod}")
"""


def _env(state_dir: Path, **extra: str) -> dict:
    env = dict(os.environ)
    env.update(
        PYTHONPATH=str(_BACKEND),
        SURGICALAI_STATE_DIR=str(state_dir),  # database.py:92. Keeps tool_specs off ~/.surgicalai
        DATABASE_URL="",  # force SQLite even if the dev shell exports a postgres URL
    )
    env.update(extra)
    return env


def _python(code: str, state_dir: Path, **extra: str) -> subprocess.CompletedProcess:
    state_dir.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=_BACKEND,
        env=_env(state_dir, **extra),
        capture_output=True,
        text=True,
        timeout=180,
    )


def _explain(code: str, proc: subprocess.CompletedProcess) -> str:
    return (
        f"`{code.strip()[:200]}` exited {proc.returncode}\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )


@pytest.fixture(scope="module")
def leaf_results(tmp_path_factory):
    if not is_split():
        return {}
    jobs = {
        m: (_LEAF_CODE.format(path=str(_PKG), mod=m), tmp_path_factory.mktemp(f"state_{m}"))
        for m in _ORDER
    }
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
        futures = {m: pool.submit(_python, code, state) for m, (code, state) in jobs.items()}
        return {m: (jobs[m][0], f.result()) for m, f in futures.items()}


@pytest.mark.skipif(not is_split(), reason="package not generated yet")
@pytest.mark.parametrize("mod", _ORDER)
def test_leaf_imports_without_running_the_facade(mod, leaf_results):
    code, proc = leaf_results[mod]
    assert proc.returncode == 0, _explain(code, proc)


def test_routers_chat_sees_facade(tmp_path):
    code = (
        "import database; database.init_db(); "
        "import routers.chat, services.pipeline as p; "
        "assert hasattr(p, 'run_natural_pipeline_stream')"
    )
    proc = _python(code, tmp_path / "state")
    assert proc.returncode == 0, _explain(code, proc)


def _tool_names(flag: str, state_dir: Path) -> list[str]:
    code = (
        "import json, services.pipeline as p; "
        "print(json.dumps([t['name'] for t in p.AGENTIC_TOOLS_V2]))"
    )
    # get_setting falls back to this env var (see database.get_setting)
    proc = _python(code, state_dir, GITHUB_CONTEXT_TOOLS_ENABLED=flag)
    assert proc.returncode == 0, _explain(code, proc)
    return json.loads(proc.stdout.strip().splitlines()[-1])  # database.py prints a banner first


@pytest.mark.parametrize("flag,key", [("false", "flag_off"), ("true", "flag_on")])
def test_agentic_tools_v2_names_stable(flag, key, tmp_path):
    assert _TOOLS_SNAP.is_file(), (
        "snapshot missing; run: cd backend && "
        ".venv/bin/python ../scripts/refactor/make_manifests.py --tools"
    )
    assert _tool_names(flag, tmp_path / "state") == json.loads(_TOOLS_SNAP.read_text())[key]
