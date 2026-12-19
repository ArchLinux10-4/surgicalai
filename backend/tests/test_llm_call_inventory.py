"""Inventory guards: a new LLM call site cannot appear without being metered/attributed.

1. Raw HTTP / non-patched SDK call sites (Gemini native, Ollama, Image Studio httpx)
   must be listed here with a reason, and the ones we meter must really call usage_meter.
2. Every file that builds an SDK client must either set a usage context itself or be
   listed as inheriting one from a request-scoped generator (with the reason).
"""
import os
import re
from pathlib import Path

import pytest

from pipeline_source import is_split, pipeline_files

_BACKEND = Path(__file__).resolve().parent.parent
_SKIP_TOP = {"tests", ".venv", ".venv-test", "venv", "node_modules"}
_PKG_INIT = _BACKEND / "services" / "pipeline" / "__init__.py"
# Same single entry whether the monolith is still pipeline.py or was just git-mv'd.
_MONO_KEY = "services/pipeline/__init__.py" if _PKG_INIT.is_file() else "services/pipeline.py"

_RAW_PIPELINE = (
    {
        "services/pipeline/llm_calls.py": (
            "Ollama and Gemini usage recorders; metered via usage_meter", True,
        ),
        "services/pipeline/chat_stream.py": (
            "Gemini native stream, wrapped in _gemini_metered", False,
        ),
        "services/pipeline/smart_pipeline.py": (
            "Gemini native stream, wrapped in _gemini_metered", False,
        ),
    }
    if is_split()
    else {
        _MONO_KEY: (
            "Gemini native (metered via _gemini_metered) and Ollama (metered, cost 0)",
            True,
        ),
    }
)

# --- 1. raw HTTP sites ------------------------------------------------------
# file -> (reason, must_reference_usage_meter)
RAW_HTTP_ALLOWLIST: dict[str, tuple[str, bool]] = {
    "routers/images.py": (
        "Image Studio Responses API over httpx; metered via record_openai_response_usage",
        True,
    ),
    "services/offline/offline_client.py": (
        "Ollama offline client: local and free, intentionally unmetered", False,
    ),
    "services/offline/offline_tools.py": (
        "Ollama tool loop: local and free, intentionally unmetered", False,
    ),
    **_RAW_PIPELINE,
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
    # os.walk with pruning: rglob would descend into .venv (thousands of files).
    for dirpath, dirnames, filenames in os.walk(_BACKEND):
        base = Path(dirpath)
        if base == _BACKEND:
            dirnames[:] = [d for d in dirnames if d not in _SKIP_TOP]
        dirnames[:] = [d for d in dirnames if d != "tests" and d != "__pycache__"]
        for name in filenames:
            if name.endswith(".py"):
                path = base / name
                yield str(path.relative_to(_BACKEND)), path.read_text(encoding="utf-8", errors="ignore")


def test_no_unlisted_raw_llm_http():
    bad = []
    for rel, text in _source_files():
        if rel in RAW_HTTP_ALLOWLIST:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if _is_raw_llm_line(line):
                bad.append(f"{rel}:{i}")
    assert not bad, (
        f"Raw LLM call outside the allowlist; meter it via usage_meter.record_manual: {bad}"
    )


def test_allowlisted_raw_sites_that_claim_metering_really_meter():
    files = dict(_source_files())
    for rel, (_reason, must_meter) in RAW_HTTP_ALLOWLIST.items():
        assert rel in files, f"stale allowlist entry: {rel}"
        if must_meter:
            assert "usage_meter" in files[rel], (
                f"{rel} is allowlisted as metered but never calls usage_meter"
            )
    for path in pipeline_files(include_init=False):
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "generate_content_stream" in line:
                assert "_gemini_metered(" in line, (
                    f"{path.name}:{i} generate_content_stream must be wrapped in _gemini_metered"
                )


# --- 2. SDK client construction --------------------------------------------
_SDK_CTOR = re.compile(r"\b(AsyncAnthropic|Anthropic|AsyncOpenAI|OpenAI)\(")
_CTX_HELPERS = ("set_usage_context", "usage_scope", "usage_purpose", "usage_probe")
_INHERIT = "inherits: runs inside chat.py generators that call set_usage_context first"
_SDK_PIPELINE = (
    {
        f"services/pipeline/{m}.py": _INHERIT
        for m in ("llm_calls", "chat_stream", "qa", "smart_pipeline", "natural_pipeline")
    }
    if is_split()
    else {_MONO_KEY: _INHERIT}
)

# file -> "ctx" (sets its own context/probe scope) or a reason it inherits the request's context
SDK_CALL_SITES: dict[str, str] = {
    "services/usage_meter.py": "inherits: patch code only mentions the classes, makes no calls",
    "services/user_memory.py": "ctx",
    "services/build_final_review.py": "ctx",
    "services/task_planner.py": "ctx",
    "services/task_runner.py": "ctx",
    "services/grok_second_qa.py": "ctx",
    "services/edit_rescue.py": "ctx",
    "services/datalab/transform.py": "ctx",
    "services/anthropic_billing.py": "ctx",  # usage_probe
    "routers/settings.py": "ctx",  # usage_probe on the key check; models.list() is free
    "routers/chat.py": "ctx",
    "routers/prompt_engineer.py": "ctx",
    "services/gpt_correction.py": (
        "inherits: called from the pipeline (asyncio.to_thread copies the context)"
    ),
    "services/grok_correction.py": (
        "inherits: called from the pipeline (asyncio.to_thread copies the context)"
    ),
    "services/grok_provider.py": "inherits: client factory used by the pipeline",
    "routers/voice.py": (
        "metered by hand: audio.transcriptions is not patched by usage_meter, so the route "
        "records each billed call with usage_meter.record_manual (see _record_voice_usage)"
    ),
    "services/context_usage/providers.py": (
        "free endpoints: only calls Anthropic messages.count_tokens and OpenAI "
        "responses.input_tokens.count, which are not billed and are not patched by "
        "usage_meter (no tokens are generated, so there is no spend to attribute)"
    ),
    "scripts/probe_model_effort.py": (
        "operator tool, not an app runtime path: opt-in live probe (needs "
        "SURGICALAI_LIVE_PROBE=1 and --yes), runs against a throwaway state dir, never "
        "calls usage_meter.install, and enforces its own --max-usd budget cap from "
        "pricing.compute_cost; its spend is intentionally outside llm_usage_events"
    ),
    **_SDK_PIPELINE,
}

# Files that build an SDK client and make PAID calls that no usage context covers and
# usage_meter does not patch. These are real, known attribution gaps (not policy
# exceptions): the strict xfail below flips to a failure the moment one is fixed, so the
# entry must then be deleted. Do not move a file into SDK_CALL_SITES to silence this.
KNOWN_UNATTRIBUTED_SPEND: dict[str, str] = {}


def test_every_sdk_call_site_is_attributed_or_explicitly_inherits():
    unknown, missing_ctx = [], []
    for rel, text in _source_files():
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        if not _SDK_CTOR.search(code):
            continue
        if rel in KNOWN_UNATTRIBUTED_SPEND:
            continue  # reported by the strict-xfail test below, not silently allowed
        kind = SDK_CALL_SITES.get(rel)
        if kind is None:
            unknown.append(rel)
        elif kind == "ctx" and not any(h in text for h in _CTX_HELPERS):
            missing_ctx.append(rel)
    assert not unknown, (
        f"New file builds an LLM SDK client: {unknown}. Set a usage context "
        "(usage_scope/set_usage_context) or add it to SDK_CALL_SITES with the reason "
        "it inherits one; otherwise its spend is unattributed."
    )
    assert not missing_ctx, f"Listed as setting a context but does not: {missing_ctx}"


def test_known_unattributed_entries_are_not_also_allowlisted():
    overlap = sorted(set(KNOWN_UNATTRIBUTED_SPEND) & set(SDK_CALL_SITES))
    assert not overlap, f"Pick one: known gap or attributed, not both: {overlap}"


@pytest.mark.xfail(
    condition=bool(KNOWN_UNATTRIBUTED_SPEND),
    strict=True,
    reason="Known unattributed paid LLM spend (see KNOWN_UNATTRIBUTED_SPEND). Fix the "
    "call site, then delete its entry; this test then passes.",
)
def test_known_unattributed_spend_sites_are_fixed():
    files = dict(_source_files())
    still_gaps = []
    for rel in KNOWN_UNATTRIBUTED_SPEND:
        assert rel in files, f"stale known-gap entry: {rel}"
        text = files[rel]
        if not any(h in text for h in (*_CTX_HELPERS, "usage_meter", "record_manual")):
            still_gaps.append(rel)
    assert not still_gaps, f"Unattributed paid LLM spend: {still_gaps}"
