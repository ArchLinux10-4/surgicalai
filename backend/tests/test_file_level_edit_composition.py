"""Several edits to one file must combine into a change that applies cleanly.

Session 53541a52 (Edit mode, 2026-12-21 05:37Z). The build agent sent 14 edit
blocks. Five of them changed ``ChatPanel`` and two changed ``Sidebar``. Three
more were file-level import edits that named the *file path* as their symbol
(``symbol: "frontend/src/components/Sidebar.tsx"``). The resolver matched that
label to the ``Sidebar`` function, could not find the import inside it, and
promoted the import edit to a "text region" built from the untouched file.

That region replaced the code already collected for the function, so the
change shipped to the reviewer was the file's top 80,000 characters with the
function body unchanged, ``useDeployActivity`` imported twice, and none of the
real edits. The reviewer scored it 2/10 and was right: applying that change
duplicates every helper above the component.

These tests drive the real pipeline with the model's own blocks. Only the model
calls are scripted. The oracle is deliberately simple: apply each edit to the
original file by plain string replacement, skipping an edit that is already
present. The shipped change, applied the way the app applies it, must give the
same file, whatever order the edits arrive in.
"""
from __future__ import annotations

import asyncio
import itertools
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from loop_harness import _text_events
from qa_heal_harness import ScriptedReviewer, qa_result, run_heal_scenario
from services.surgical_editor import apply_change

BLOCKS = json.loads(
    (Path(__file__).parent / "data" / "edit_blocks_file_level_imports_53541a52.json").read_text()
)

SIDEBAR = "frontend/src/components/Sidebar.tsx"
CHATPANEL = "frontend/src/components/ChatPanel.tsx"

# Enough top-level code between the imports and the component that a window
# stretching from one to the other is large and obviously wrong.
_HELPERS = "\n".join(f"function Helper{i}() {{\n  return {i}\n}}\n" for i in range(60))

SIDEBAR_SRC = f"""import {{ useState, useEffect }} from 'react'
import {{ useAppStore }} from '../stores/appStore'
import {{ api }} from '../api/client'
import {{ ChatSession, FileNode, Repository, SessionFile }} from '../types'

{_HELPERS}
export function Sidebar() {{
  const settings = useAppStore(s => s.settings)
  const deployRail = useAppStore(s => s.deployRail)
  const offlineModeActive = !!settings?.ollama_enabled
  const items = ['vercel', 'railway'].map(id => {{
          const railPhase =
            (id === 'vercel' || id === 'railway') ? deployRail[id] : undefined
          return <div key={{id}}>{{railPhase}}</div>
  }})
  return <div>{{items}}</div>
}}
"""

CHATPANEL_SRC = f"""import {{ useState }} from 'react'
import {{ api }} from '../api/client'
import {{ messageTitle, newPastedId, parsePastedBlocks,
  PastedBlock }} from '../utils/pasted'

{_HELPERS}
export function ChatPanel() {{
  const setSessions = useAppStore(s => s.setSessions)
  const launchFresh = (sid: string, text: string, isFirst: boolean) => {{
    const autoNameSession = () => {{
      api.chat.renameSession(sid, messageTitle(text))
        .then(() => api.chat.getSessions().then(setSessions).catch(() => {{}}))
        .catch(() => {{}})
    }}
    sentMessageRef.current = text
    doStream(sid, text, isFirst, autoNameSession)
  }}
  const doStream = (sessionId: string, text: string, isFirst: boolean, done: () => void) => {{
    let streamModel = ''
    const planUpdate: {{ current: PlanUpdateNote | null }} = {{ current: null }}
    let accumulated = ''
    api.stream.smart(
      sessionId,
      (progress) => {{
        setSessionStreamProgress(sessionId, progress)
        if (useAppStore.getState().activeSessions !== sessionId) return
        setProgressHistory(prev => {{
          return prev
        }})
      }},
      (token) => {{ accumulated += token; queueStreamingText(sessionId, accumulated) }},
    )
  }}
  return <div />
}}
"""


def _blocks(filename: str, *indexes: int) -> list[dict]:
    """The logged blocks for one file, picked by their position in that file's list."""
    mine = [b for b in BLOCKS if b["filename"] == filename]
    return [mine[i] for i in indexes] if indexes else mine


SIDEBAR_BLOCKS = _blocks(SIDEBAR)      # [hook call, rail phase, import (2 lines), import (1 line)]
CHATPANEL_BLOCKS = _blocks(CHATPANEL)  # [rename, pass-through, helper, progress, token, import]


def _file(filename: str, content: str) -> dict:
    return {"id": filename, "filename": filename, "content": content,
            "language": "typescript", "file_type": "code"}


def oracle(pristine: str, blocks: list[dict]) -> str:
    """Apply each edit by plain string replacement, skipping one that is already present."""
    text = pristine
    for b in blocks:
        old, new = b["old_code"], b["new_code"]
        if text.count(old) == 1 and new not in text:
            text = text.replace(old, new, 1)
    return text


def apply_card(card: dict, filename: str, pristine: str) -> str:
    """Apply a card's changes for one file exactly as the app does."""
    text = pristine
    for ch in card["changes_by_file"][filename]["changes"]:
        sym = ch["symbol"]
        change = SimpleNamespace(
            new_code=ch["new_code"], original_code=ch.get("original_code") or "",
            operations=ch.get("operations") or [], applied=False,
            symbol=SimpleNamespace(start_line=sym["start_line"], end_line=sym["end_line"], code=sym["code"]),
        )
        text = apply_change(text, change)
    return text


def ship(monkeypatch, files: list[dict], blocks: list[dict]):
    """Run the real pipeline on one scripted agent turn. Returns (trace, reviewer)."""
    turn = "".join("<surgical_edit>" + json.dumps(b) + "</surgical_edit>" for b in blocks)
    reviewer = ScriptedReviewer(lambda shown: qa_result("safe", 9, "ok"))
    trace = asyncio.run(run_heal_scenario(
        monkeypatch, request="Show deploy activity in the sidebar", files=files,
        rounds=[_text_events(turn)], reviewer=reviewer,
    ))
    return trace


# ── the failure from the log ────────────────────────────────────────────────

def test_logged_sidebar_edits_apply_to_the_file_the_model_asked_for(monkeypatch):
    trace = ship(monkeypatch, [_file(SIDEBAR, SIDEBAR_SRC)], SIDEBAR_BLOCKS)
    shipped = apply_card(trace.final_card(), SIDEBAR, SIDEBAR_SRC)
    assert shipped == oracle(SIDEBAR_SRC, SIDEBAR_BLOCKS)


def test_logged_chatpanel_edits_apply_to_the_file_the_model_asked_for(monkeypatch):
    trace = ship(monkeypatch, [_file(CHATPANEL, CHATPANEL_SRC)], CHATPANEL_BLOCKS)
    shipped = apply_card(trace.final_card(), CHATPANEL, CHATPANEL_SRC)
    assert shipped == oracle(CHATPANEL_SRC, CHATPANEL_BLOCKS)


def test_the_reviewer_sees_the_function_edits_and_the_import_as_separate_small_changes(monkeypatch):
    """What the reviewer scored 2/10 was a file-sized change with no planned edit in it.

    The function change shows the function edits and nothing from outside it. The import is its
    own small change, and the model's duplicate import edit is not a second one.
    """
    trace = ship(monkeypatch, [_file(SIDEBAR, SIDEBAR_SRC)], SIDEBAR_BLOCKS)
    function = [r for r in trace.reviews if r.symbol == "Sidebar"]
    assert len(function) == 1
    assert "useDeployActivity(!offlineModeActive)" in function[0].new_code
    assert "deployActive[id]" in function[0].new_code
    assert "function Helper0" not in function[0].new_code, "the reviewer was shown code from outside the symbol"
    assert "import {" not in function[0].new_code
    imports = [r for r in trace.reviews if r.symbol != "Sidebar"]
    assert len(imports) == 1
    assert imports[0].new_code.count("import { useDeployActivity }") == 1
    assert len(imports[0].new_code.splitlines()) <= 4


def test_the_import_is_added_once(monkeypatch):
    trace = ship(monkeypatch, [_file(SIDEBAR, SIDEBAR_SRC)], SIDEBAR_BLOCKS)
    shipped = apply_card(trace.final_card(), SIDEBAR, SIDEBAR_SRC)
    assert shipped.count("import { useDeployActivity }") == 1
    assert shipped.count("function Helper0") == 1


# ── order must not matter ───────────────────────────────────────────────────

@pytest.mark.parametrize("order", list(itertools.permutations(range(4))), ids=lambda o: "".join(map(str, o)))
def test_sidebar_edits_compose_in_any_order(monkeypatch, order):
    blocks = [SIDEBAR_BLOCKS[i] for i in order]
    trace = ship(monkeypatch, [_file(SIDEBAR, SIDEBAR_SRC)], blocks)
    shipped = apply_card(trace.final_card(), SIDEBAR, SIDEBAR_SRC)
    assert shipped == oracle(SIDEBAR_SRC, SIDEBAR_BLOCKS)


@pytest.mark.parametrize("position", range(6))
def test_chatpanel_import_edit_composes_at_any_position(monkeypatch, position):
    code, imp = CHATPANEL_BLOCKS[:-1], CHATPANEL_BLOCKS[-1]
    blocks = code[:position] + [imp] + code[position:]
    trace = ship(monkeypatch, [_file(CHATPANEL, CHATPANEL_SRC)], blocks)
    shipped = apply_card(trace.final_card(), CHATPANEL, CHATPANEL_SRC)
    assert shipped == oracle(CHATPANEL_SRC, CHATPANEL_BLOCKS)


def test_a_lone_import_edit_is_described_to_the_reviewer_and_applies(monkeypatch):
    """With no other edit to the symbol, the import is the whole change.

    The symbol itself is untouched, so the reviewer must be told about the file-level
    edit or it sees an empty change and blocks a correct one.
    """
    imp = dict(SIDEBAR_BLOCKS[3], symbol="Sidebar")
    trace = ship(monkeypatch, [_file(SIDEBAR, SIDEBAR_SRC)], [imp])
    card = trace.final_card()
    assert apply_card(card, SIDEBAR, SIDEBAR_SRC) == oracle(SIDEBAR_SRC, [imp])
    assert len(card["changes_by_file"][SIDEBAR]["changes"]) == 1
    (review,) = trace.reviews
    assert "import { useDeployActivity }" in review.description + review.new_code + review.same_run


def test_a_lone_import_edit_is_described_to_the_reviewer_and_applies(monkeypatch):
    """With no other edit to the symbol, the import is the whole change.

    The symbol itself is untouched, so the reviewer must be told about the file-level
    edit or it sees an empty change and blocks a correct one.
    """
    imp = dict(SIDEBAR_BLOCKS[3], symbol="Sidebar")
    trace = ship(monkeypatch, [_file(SIDEBAR, SIDEBAR_SRC)], [imp])
    card = trace.final_card()
    assert apply_card(card, SIDEBAR, SIDEBAR_SRC) == oracle(SIDEBAR_SRC, [imp])
    assert len(card["changes_by_file"][SIDEBAR]["changes"]) == 1
    (review,) = trace.reviews
    assert "import { useDeployActivity }" in review.description + review.new_code + review.same_run


def test_two_files_with_file_level_edits_do_not_affect_each_other(monkeypatch):
    files = [_file(SIDEBAR, SIDEBAR_SRC), _file(CHATPANEL, CHATPANEL_SRC)]
    blocks = [SIDEBAR_BLOCKS[0], CHATPANEL_BLOCKS[0], SIDEBAR_BLOCKS[2], CHATPANEL_BLOCKS[5],
              SIDEBAR_BLOCKS[1], CHATPANEL_BLOCKS[1], SIDEBAR_BLOCKS[3]] + CHATPANEL_BLOCKS[2:5]
    card = ship(monkeypatch, files, blocks).final_card()
    assert apply_card(card, SIDEBAR, SIDEBAR_SRC) == oracle(SIDEBAR_SRC, SIDEBAR_BLOCKS)
    assert apply_card(card, CHATPANEL, CHATPANEL_SRC) == oracle(CHATPANEL_SRC, CHATPANEL_BLOCKS)
