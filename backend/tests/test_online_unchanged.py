"""The offline tool work must not change what cloud models are sent.

A change here that is meant to reach online models: refresh the snapshot with
``python tests/test_online_unchanged.py`` (from ``backend/``) and review the diff.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import sys
from pathlib import Path

SNAPSHOT = Path(__file__).parent / "data" / "online_snapshot.json"


def _digest(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def current() -> dict:
    from services import grok_agent_tools as gat
    from services import outside_access
    from services.pipeline import prompts

    out = {}
    # The Mac app adds to run_local's text. Snapshot what hosted and Docker send.
    on_mac = outside_access._on_mac
    outside_access._on_mac = lambda: False
    live = gat._live_web_guidance
    gat._live_web_guidance = lambda: "(today's date)"  # otherwise changes daily
    for build in (gat.build_grok_agent_tools, gat.build_grok_system_suffix):
        flags = {
            name: True for name in inspect.signature(build).parameters
            if name.endswith("_enabled")
        }
        for mode in ("ask", "plan", "edit", "agent"):
            for label, kwargs in (("all", flags), ("none", {})):
                out[f"{build.__name__}:{mode}:{label}"] = _digest(build(mode=mode, **kwargs))
    gat._live_web_guidance = live
    outside_access._on_mac = on_mac
    for name, value in vars(prompts).items():
        if isinstance(value, str) and name.isupper() and not name.startswith("_"):
            out[f"prompts.{name}"] = _digest(value)
    return out


def test_cloud_tools_and_prompts_are_unchanged():
    saved = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    now = current()
    changed = sorted(k for k in set(saved) | set(now) if saved.get(k) != now.get(k))
    assert not changed, f"Cloud tool lists or prompts changed: {changed}"


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    SNAPSHOT.write_text(json.dumps(current(), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(SNAPSHOT)
