"""SURGICALAI_STATE_DIR without polluting other tests (subprocess imports)."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def _import_path(env: dict, module: str, attr: str) -> str:
    env = {**os.environ, **env}
    env.pop("DATABASE_URL", None)
    code = f"import {module}; print({module}.{attr})"
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    lines = [ln.strip() for ln in out.stdout.strip().splitlines() if ln.strip()]
    return lines[-1]


def test_state_dir_defaults_to_home_dot_surgicalai():
    with tempfile.TemporaryDirectory() as home:
        state = str(Path(home) / ".surgicalai" / "surgicalai.db")
        spill = str(Path(home) / ".surgicalai" / "usage_spill.jsonl")
        env = {"HOME": home}
        assert _import_path(env, "database", "DB_PATH") == state
        assert _import_path(env, "services.usage_meter", "_SPILL_PATH") == spill


def test_state_dir_override():
    with tempfile.TemporaryDirectory() as home:
        with tempfile.TemporaryDirectory() as state_root:
            state = str(Path(state_root) / "surgicalai.db")
            spill = str(Path(state_root) / "usage_spill.jsonl")
            env = {"HOME": home, "SURGICALAI_STATE_DIR": state_root}
            assert _import_path(env, "database", "DB_PATH") == state
            assert _import_path(env, "services.usage_meter", "_SPILL_PATH") == spill