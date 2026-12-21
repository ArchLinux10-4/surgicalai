"""Step 2: an LLM-only block caused by a sibling-defined name is rechecked once, never a machine block."""
import asyncio
from types import SimpleNamespace

from services.qa_recheck import (
    candidate_names, names_defined_by_siblings, recheck_composed, recheck_eligible, sibling_diffs,
)

BLOCKED = {
    "verdict": "blocked", "qa_score": 4,
    "summary": "references CHAT_USER_COLUMN, which is not defined anywhere in the visible code",
    "import_issues": ["`CHAT_USER_COLUMN` is a new identifier that no constant defines"],
    "logic_errors": [], "block_sources": [],
}


def shells():
    sym = lambda n, code="": SimpleNamespace(name=n, code=code)  # noqa: E731
    return [
        {"filename": "f.py", "symbol": sym("region"), "new_code": "def go():\n    return 1", "description": "rename", "_extra_ops": []},
        {"filename": "f.py", "symbol": sym("maybe_title_chat", "def old(): pass"), "new_code": "def new(): return CHAT_USER_COLUMN", "description": "scope", "_extra_ops": []},
        {"filename": "f.py", "symbol": sym("f.py", "CHATS_TABLE = 'chats'"), "new_code": "CHATS_TABLE = 'chat_sessions'\nCHAT_USER_COLUMN = \"user_id\"", "description": "const", "_extra_ops": []},
    ]


def test_names_come_from_the_finding_and_must_be_defined_by_a_sibling():
    assert "CHAT_USER_COLUMN" in candidate_names(BLOCKED)
    assert names_defined_by_siblings(BLOCKED, 'CHAT_USER_COLUMN = "user_id"\n') == ["CHAT_USER_COLUMN"]
    assert names_defined_by_siblings(BLOCKED, "x = 1") == []


def test_eligibility_gates():
    s = shells()
    assert recheck_eligible(BLOCKED, s, 1) == ["CHAT_USER_COLUMN"]
    assert recheck_eligible(dict(BLOCKED, block_sources=["tsc"]), s, 1) == []
    assert recheck_eligible(dict(BLOCKED, machine_verified=True), s, 1) == []
    assert recheck_eligible(dict(BLOCKED, verdict="safe"), s, 1) == []
    assert recheck_eligible(dict(BLOCKED, summary="logic is wrong", import_issues=[]), s, 1) == []


def test_sibling_diffs_carry_the_companion_text_and_are_capped():
    text = sibling_diffs(shells(), 1)
    assert 'CHAT_USER_COLUMN = "user_id"' in text and "def old()" not in text.split("[Sibling change f.py")[0]
    big = shells()
    big[2]["new_code"] = "x" * 20000
    assert len(sibling_diffs(big, 1)) < 6100


def _run(coro):
    return asyncio.run(coro)


def test_recheck_clears_the_block_once_on_a_safe_result():
    s, results, logs = shells(), [{"verdict": "safe", "qa_score": 9}, dict(BLOCKED), {"verdict": "safe", "qa_score": 8}], []
    calls = []

    async def run_qa(cs, extra):
        calls.append(extra)
        return {"verdict": "safe", "qa_score": 8, "summary": "ok", "hard_blocked": True, "block_sources": ["llm"]}

    changed = _run(recheck_composed(s, results, run_qa=run_qa, dlog=lambda e, **k: logs.append(e)))
    assert changed == [1] and len(calls) == 1 and 'CHAT_USER_COLUMN = "user_id"' in calls[0]
    assert results[1]["recheck"] == "composed" and results[1]["hard_blocked"] is False and results[1]["block_sources"] == []
    assert "qa_recheck_composed" in logs


def test_a_still_blocked_result_keeps_the_original_and_a_failure_never_breaks_delivery():
    s, results = shells(), [{"verdict": "safe"}, dict(BLOCKED), {"verdict": "safe"}]

    async def still(cs, extra):
        return {"verdict": "blocked", "qa_score": 3}

    assert _run(recheck_composed(s, results, run_qa=still, dlog=lambda *a, **k: None)) == []
    assert results[1]["qa_score"] == 4

    async def boom(cs, extra):
        raise RuntimeError("down")

    assert _run(recheck_composed(s, results, run_qa=boom, dlog=lambda *a, **k: None)) == []
