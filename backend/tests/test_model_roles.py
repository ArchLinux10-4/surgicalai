import json
import os
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
ALLOW = {
    "services/model_roles.py",
    "routers/settings.py",
    "services/model_capabilities.py",
    "services/pipeline/model_caps.py",
    "services/openai_model_caps.py",
    "services/grok_provider.py",
    "database.py",
    "services/datalab/transform.py",
    "services/gpt_correction.py",
    # User-selected model defaults and catalogs, not a job role.
    "services/pipeline/common.py",
    "main.py",
    "routers/chat.py",
    "services/plan_artifact.py",
    # Same user-picked architect_model fallback ("gpt-4.1") as routers/chat.py: the meter
    # must report on the model the session actually uses when the setting is unset.
    "services/context_usage/report.py",
}
LIT = re.compile(r'"(claude-(?:sonnet|opus|haiku|fable)-[0-9][0-9a-z\-]*|gpt-4\.1(?:-mini)?)"')


def _source_files():
    # os.walk with pruning: rglob would descend into .venv (thousands of files).
    skip = {".venv", ".venv-test", "venv", "node_modules", "__pycache__", "site-packages"}
    top_skip = {"tests", "scripts"}
    for dirpath, dirnames, filenames in os.walk(ROOT):
        top = pathlib.Path(dirpath) == ROOT
        dirnames[:] = [d for d in dirnames if d not in skip and not (top and d in top_skip)]
        for name in filenames:
            if name.endswith(".py"):
                yield pathlib.Path(dirpath) / name


def test_roles_are_priced_and_distinct():
    roles = json.loads((ROOT / "data/model_roles.json").read_text())["roles"]
    prices = json.loads((ROOT / "data/model_prices.json").read_text())["models"]
    for role, model in roles.items():
        assert model in prices, (role, model)
    for r in ("qa", "qa_correction", "plan_step"):
        assert roles["qa_refusal_fallback"] != roles[r]


def test_no_model_literals_outside_config():
    bad = []
    for p in _source_files():
        rel = p.relative_to(ROOT).as_posix()
        if rel in ALLOW:
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if LIT.search(line) and not line.lstrip().startswith("#"):
                bad.append(f"{rel}:{n}")
    assert not bad, bad
