"""Fail when new raw LLM HTTP call sites appear outside the allowlist."""
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent
_SKIP_DIRS = {"tests", "services/tests"}

_ALLOWLIST_FILES = {
    "routers/images.py",
    "services/offline/offline_client.py",
    "services/pipeline.py",
}

def _is_raw_llm_line(line: str) -> bool:
    if "httpx" not in line and "requests." not in line:
        return False
    if "api.openai.com" in line or "api.anthropic.com" in line or "api.x.ai" in line:
        return True
    if "/api/chat" in line and "ollama" in line.lower():
        return True
    if "generate_content_stream" in line or "generate_content(" in line:
        return True
    return False


def test_no_unlisted_raw_llm_http():
    bad: list[str] = []
    for path in _BACKEND.rglob("*.py"):
        parts = path.relative_to(_BACKEND).parts
        if parts[0] in _SKIP_DIRS or path.name == "pipeline.py" and parts[0] == "pipeline.py":
            continue
        if len(parts) > 1 and parts[0] in _SKIP_DIRS:
            continue
        rel = str(path.relative_to(_BACKEND))
        if rel == "pipeline.py":
            continue
        for i, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if not _is_raw_llm_line(line):
                continue
            if any(rel == a or rel.startswith(a) for a in _ALLOWLIST_FILES):
                continue
            bad.append(f"{rel}:{i}")
    assert not bad, f"Add allowlist entry or SDK-route via usage_meter: {bad}"