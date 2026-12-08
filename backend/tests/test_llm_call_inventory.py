"""Inventory guards: a new LLM call site cannot appear without being metered/attributed.

1. Raw HTTP / non-patched SDK call sites (Gemini native, Ollama, Image Studio httpx)
   must be listed here with a reason, and the ones we meter must really call usage_meter.
2. Every file that builds an SDK client must either set a usage context itself or be
   listed as inheriting one from a request-scoped generator (with the reason).
"""
import re
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent
_SKIP_TOP = {"tests", ".venv", "venv", "node_modules"}

# --- 1. raw HTTP sites ------------------------------------------------------
# file -> (reason, must_reference_usage_meter)
RAW_HTTP_ALLOWLIST: dict[str, tuple[str, bool]] = {
    "routers/images.py": ("Image Studio Responses API over httpx; metered via record_openai_response_usage", True),
    "services/pipeline/llm_calls.py": ("Ollama and Gemini usage recorders; metered via usage_meter", True),
    "services/pipeline/chat_stream.py": ("Gemini native stream, wrapped in _gemini_metered", False),
    "services/pipeline/smart_pipeline.py": ("Gemini native stream, wrapped in _gemini_metered", False),
    "services/offline/offline_client.py": ("Ollama offline client: local and free, intentionally unmetered", False),
    "services/offline/offline_tools.py": ("Ollama tool loop: local and free, intentionally unmetered", False),
}


def _is_raw_llm_line(line: str) -> bool:
    if "httpx" not in line and "requests." not in line and "generate_content" not in line:
        return False
    if "api.openai.com" in line or "api.anthropic.com" in line or "api.x.ai" in line:
        return True
    if "/api/chat" in line and "ollama" in line.lower():
        return True
    if "generate_content_stream" in line or "generate_content(" in line:
        return True
    return False


def _source_files():
    for path in _BACKEND.rglob("*.py"):
        rel = path.relative_to(_BACKEND)
        if rel.parts[0] in _SKIP_TOP or "tests" in rel.parts:
            continue
        yield str(rel), path.read_text(encoding="utf-8", errors="ignore")


def test_no_unlisted_raw_llm_http():
    bad = []
    for rel, text in _source_files():
        if rel in RAW_HTTP_ALLOWLIST:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if _is_raw_llm_line(line):
                bad.append(f"{rel}:{i}")
    assert not bad, f"Raw LLM call outside the allowlist; meter it via usage_meter.record_manual: {bad}"


def test_allowlisted_raw_sites_that_claim_metering_really_meter():
    files = dict(_source_files())
    for rel, (_reason, must_meter) in RAW_HTTP_ALLOWLIST.items():
        assert rel in files, f"stale allowlist entry: {rel}"
        if must_meter:
            assert "usage_meter" in files[rel], f"{rel} is allowlisted as metered but never calls usage_meter"
    for rel in ("services/pipeline/chat_stream.py", "services/pipeline/smart_pipeline.py"):
        text = files[rel]
        for i, line in enumerate(text.splitlines(), 1):
            if "generate_content_stream" in line:
                assert "_gemini_metered(" in line, f"{rel}:{i} generate_content_stream must be wrapped in _gemini_metered"


# --- 2. SDK client construction --------------------------------------------
_SDK_CTOR = re.compile(r"\b(AsyncAnthropic|Anthropic|AsyncOpenAI|OpenAI)\(")
_CTX_HELPERS = ("set_usage_context", "usage_scope", "usage_purpose", "usage_probe")

# file -> "ctx" (sets its own context/probe scope) or a reason it inherits the request's context
SDK_CALL_SITES: dict[str, str] = {
    "services/usage_meter.py": "inherits: patch code only mentions the classes, makes no calls",
    "services/user_memory.py": "ctx",
    "services/task_planner.py": "ctx",
    "services/task_runner.py": "ctx",
    "services/grok_second_qa.py": "ctx",
    "services/edit_rescue.py": "ctx",
    "services/datalab/transform.py": "ctx",
    "services/anthropic_billing.py": "ctx",  # usage_probe
    "routers/settings.py": "ctx",  # usage_probe on the key check; models.list() is free
    "routers/chat.py": "ctx",
    "services/pipeline/llm_calls.py": "inherits: runs inside chat.py generators that call set_usage_context first",
    "services/pipeline/chat_stream.py": "inherits: runs inside chat.py generators that call set_usage_context first",
    "services/pipeline/qa.py": "inherits: runs inside chat.py generators that call set_usage_context first",
    "services/pipeline/smart_pipeline.py": "inherits: runs inside chat.py generators that call set_usage_context first",
    "services/pipeline/natural_pipeline.py": "inherits: runs inside chat.py generators that call set_usage_context first",
    "services/gpt_correction.py": "inherits: called from the pipeline (asyncio.to_thread copies the context)",
    "services/grok_correction.py": "inherits: called from the pipeline (asyncio.to_thread copies the context)",
    "services/grok_provider.py": "inherits: client factory used by the pipeline",
}


def test_every_sdk_call_site_is_attributed_or_explicitly_inherits():
    unknown, missing_ctx = [], []
    for rel, text in _source_files():
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        if not _SDK_CTOR.search(code):
            continue
        kind = SDK_CALL_SITES.get(rel)
        if kind is None:
            unknown.append(rel)
        elif kind == "ctx" and not any(h in text for h in _CTX_HELPERS):
            missing_ctx.append(rel)
    assert not unknown, (
        f"New file builds an LLM SDK client: {unknown}. Set a usage context (usage_scope/set_usage_context) "
        "or add it to SDK_CALL_SITES with the reason it inherits one; otherwise its spend is unattributed."
    )
    assert not missing_ctx, f"Listed as setting a context but does not: {missing_ctx}"
