"""Session d5a49d0b: a GPT-6.2 build step was refused, then its retry crashed.

OLD_BLOCK is ChatPanel.tsx lines 424-472; EDIT_1 and EDIT_2 are the two
new_code payloads GPT sent for that range, copied from the debug log.
"""
import asyncio
import pathlib
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))

from services import pipeline as p  # noqa: E402

OLD_BLOCK = r"""            {msg.content && (() => {
              const narrative = stripInternalTags(reply)
              const hasCards = Boolean(surgicalResult)
              const longNarrative = narrative.length > 280
              const collapseNarrative = hasCards && longNarrative && !narrativeOpen
              return (
                <div>
                  {collapseNarrative ? (
                    <button
                      type="button"
                      onClick={() => {
                        setNarrativeOpen(true)
                        clientLog('chat_narrative_toggled', {
                          open: true,
                          contentLen: narrative.length,
                          hasCards: true,
                        }, sessionId)
                      }}
                      className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg border border-border/50 bg-surface/40 text-left hover:bg-overlay/40 transition-colors"
                    >
                      <span className="text-[12px] text-muted truncate flex-1">
                        {narrative.replace(/\s+/g, ' ').slice(0, 120)}…
                      </span>
                      <span className="text-[11px] font-semibold text-accent flex-shrink-0">Show summary</span>
                    </button>
                  ) : (
                    <>
                      <AssistantMarkdown text={narrative} />
                      {hasCards && longNarrative && (
                        <button
                          type="button"
                          onClick={() => {
                            setNarrativeOpen(false)
                            clientLog('chat_narrative_toggled', {
                              open: false,
                              contentLen: narrative.length,
                              hasCards: true,
                            }, sessionId)
                          }}
                          className="mt-1 text-[11px] font-semibold text-muted hover:text-ink"
                        >
                          Hide summary
                        </button>
                      )}
                    </>
                  )}
                </div>
              )
            })()}
"""

EDIT_1 = r"""            {msg.content && (() => {
              const narrative = stripInternalTags(reply)
              if (!narrative.trim()) return null
              const hasCards = Boolean(surgicalResult)
              const longNarrative = narrative.length > 280
              return hasCards && longNarrative ? (
                <AssistantSummary
                  text={narrative}
                  onToggle={(open) =>
                    clientLog('chat_narrative_toggled', {
                      open,
                      contentLen: narrative.length,
                      hasCards,
                    }, sessionId)
                  }
                />
              ) : (
                <div>
                  <AssistantMarkdown text={narrative} />
                </div>
              )
            })()}"""

EDIT_2 = r"""            {msg.content && (() => {
              const narrative = stripInternalTags(reply)
              if (!narrative.trim()) return null
              const hasCards = Boolean(surgicalResult)
              const longNarrative = narrative.length > 280
              return (
                <div>
                  {hasCards && longNarrative ? (
                    <AssistantSummary
                      text={narrative}
                      onToggle={(open) => {
                        clientLog('chat_narrative_toggled', {
                          open,
                          contentLen: narrative.length,
                          hasCards: true,
                        }, sessionId)
                      }}
                    />
                  ) : (
                    <AssistantMarkdown text={narrative} />
                  )}
                </div>
              )
            })()}"""

SPAN = len(OLD_BLOCK.splitlines())
SYMBOL = "function f() {\n" + OLD_BLOCK + "}\n"


@pytest.mark.parametrize("new_code", [EDIT_1, EDIT_2])
def test_logged_edits_apply_by_line_number(new_code):
    full, ok, reason = p._apply_snippet_by_lines(SYMBOL, 1, 2, SPAN + 1, new_code)
    assert ok, reason
    assert full == "function f() {\n" + new_code + "\n}\n"


@pytest.mark.parametrize("new_code", [EDIT_1, EDIT_2])
def test_logged_edits_splice_in_the_plan_chain(new_code):
    assert p._plan_chain_splice_method(SPAN, new_code, None, SYMBOL, old_block=OLD_BLOCK) == "line_splice"


def test_matching_old_code_still_wins_in_the_plan_chain():
    method = p._plan_chain_splice_method(SPAN, EDIT_1, OLD_BLOCK, SYMBOL, old_block=OLD_BLOCK)
    assert method == "old_code_fallback"


def _swap_first(code):
    return "\n".join(["            {other && (() => {"] + code.splitlines()[1:])


def _swap_last(code):
    return "\n".join(code.splitlines()[:-1] + ["            })}"])


@pytest.mark.parametrize("new_code", [
    _swap_first(EDIT_1),
    _swap_last(EDIT_1),
    EDIT_1.replace("if (!narrative.trim()) return null", "if (!narrative.trim()) { return null"),
    EDIT_1.replace("if (!narrative.trim()) return null", "// ... rest unchanged"),
    EDIT_1.replace("if (!narrative.trim()) return null", "{/* existing buttons */}"),
    "\n".join(EDIT_1.splitlines()[:3] + EDIT_1.splitlines()[-3:]),
], ids=["first-line", "last-line", "unbalanced", "placeholder", "jsx-placeholder", "too-short"])
def test_a_rewrite_that_is_not_anchored_is_still_refused(new_code):
    full, ok, reason = p._apply_snippet_by_lines(SYMBOL, 1, 2, SPAN + 1, new_code)
    assert not ok and "line_splice_content_loss" in reason


def test_punctuation_is_not_an_anchor():
    old = "{\n" + "  a()\n" * 20 + "}\n"
    assert p._line_splice_would_lose_content(22, "{\n" + "  b()\n" * 7 + "}", old)


def test_large_blocks_get_no_exception():
    old = "if (x) {\n" + "  a()\n" * 100 + "}\n"
    assert p._line_splice_would_lose_content(102, "if (x) {\n" + "  b()\n" * 50 + "}", old)


def test_retry_prompt_asks_for_old_code_after_content_loss():
    prompt = p._build_symbol_correction([{
        "filename": "a.tsx", "symbol": "f", "new_code": EDIT_1,
        "_snippet_reason": "line_splice_content_loss:span=49,new=22",
        "_symbol_code": "x\n" * 150, "_symbol_start": 1,
    }], {})
    assert "quoting the WHOLE block" in prompt
    for steer in ("never fails", "PREFERRED", "leave old_code out", "BEST: use"):
        assert steer not in prompt, steer


# ── The retry: a GPT-format image must reach Claude as an image block ────────

class _Stream:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get_final_message(self):
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="ok")],
                               stop_reason="end_turn", usage=None)


class _Claude:
    def __init__(self):
        self.sent = []
        self.messages = SimpleNamespace(stream=self._stream)

    def _stream(self, **kwargs):
        self.sent.append(kwargs)
        return _Stream()


def _send(messages):
    client = _Claude()
    asyncio.run(p._safe_claude_call(client, model="claude-sonnet-5-5",
                                    desired_text_tokens=1000, messages=messages))
    return client.sent[0]["messages"]


def test_openai_image_parts_are_sent_to_claude_as_image_blocks():
    original = [{"role": "user", "content": [
        {"type": "text", "text": "see"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}},
    ]}]
    sent = _send(original)
    assert sent[0]["content"][1] == {
        "type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}}
    assert sent[0]["content"][0] == {"type": "text", "text": "see"}
    assert original[0]["content"][1]["type"] == "image_url"  # GPT still needs its shape


def test_messages_without_images_are_passed_through_untouched():
    messages = [{"role": "user", "content": "hi"}]
    assert _send(messages) is messages
