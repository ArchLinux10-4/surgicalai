"""Each submodule imports alone; production importers still see the facade."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import services.pipeline as pipeline

_BACKEND = Path(__file__).resolve().parents[1]
_MAP = Path(__file__).resolve().parents[2] / "scripts" / "refactor" / "module_map.json"
_PKG = _BACKEND / "services" / "pipeline"
_TOOLS_SNAP = Path(__file__).resolve().parent / "data" / "agentic_tools_v2_names.json"


def test_each_submodule_imports_in_subprocess(tmp_path):
    if not _PKG.is_dir():
        return
    order = json.loads(_MAP.read_text())["order"]
    env = {
        **{k: v for k, v in __import__("os").environ.items()},
        "PYTHONPATH": str(_BACKEND),
        # tool_specs reads get_setting at import; isolate from the suite DB.
        "DATABASE_URL": "",
    }
    db_path = tmp_path / "import_smoke.db"
    for mod in order:
        last_err = ""
        ok = False
        for _ in range(2):
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import os; os.environ.setdefault('DATABASE_URL',''); "
                    f"import services.pipeline.{mod}",
                ],
                cwd=_BACKEND,
                capture_output=True,
                text=True,
                env={**env, "SURGICALAI_DB_PATH": str(db_path)},
            )
            if proc.returncode == 0:
                ok = True
                break
            last_err = proc.stderr
        assert ok, f"{mod} failed:\n{last_err}"


def test_routers_chat_sees_facade():
    proc = subprocess.run(
        [sys.executable, "-c",
         "import routers.chat; import services.pipeline as p; "
         "assert hasattr(p, 'run_natural_pipeline_stream')"],
        cwd=_BACKEND,
        capture_output=True,
        text=True,
        env={**dict(**{k: v for k, v in __import__('os').environ.items()}), "PYTHONPATH": str(_BACKEND)},
    )
    assert proc.returncode == 0, proc.stderr


def test_agentic_tools_v2_names_stable():
    names = [t["name"] for t in pipeline.AGENTIC_TOOLS_V2]
    if _TOOLS_SNAP.is_file():
        assert names == json.loads(_TOOLS_SNAP.read_text())
    else:
        _TOOLS_SNAP.write_text(json.dumps(names, indent=1) + "\n")
        assert names  # first run records snapshot
