"""TypeScript generics are not JSX tags.

Seen live (session e0d6eb8f, InlineDiffCard.tsx): inserting a helper that
contained ``Record<string, number>`` / ``useState<QAResult>`` made the tag-parity
check read ``<string>`` / ``<QAResult>`` as unclosed tags. The edit was then
"promoted" to a full-symbol replacement, which deleted the rest of the symbol
(``parseDiffStartLine`` lost its body; QA scored it blocked and a correction had
to rebuild it).
"""
from services.pipeline.snippet_apply import (
    _apply_snippet_to_symbol,
    _delimiter_parity_reason,
)

SYMBOL = (
    "function parseDiffStartLine(diff: string): number {\n"
    "  const m = diff.match(/@@ -\\d+(?:,\\d+)? \\+(\\d+)/)\n"
    "  return m ? parseInt(m[1], 10) : 1\n"
    "}"
)
ANCHOR = "  const m = diff.match(/@@ -\\d+(?:,\\d+)? \\+(\\d+)/)"


def test_generic_in_inserted_code_is_not_a_tag_imbalance():
    new = ANCHOR + "\n  const rank: Record<string, number> = { safe: 0 }"
    assert _delimiter_parity_reason(ANCHOR, new, "x.tsx") is None


def test_insert_after_anchor_keeps_the_rest_of_the_symbol():
    new = ANCHOR + "\n  const rank: Record<string, number> = { safe: 0 }"
    result, ok, reason = _apply_snippet_to_symbol(SYMBOL, ANCHOR, new, "x.tsx")
    assert ok, reason
    assert "promoted_full_symbol" not in str(reason)
    assert "return m ? parseInt(m[1], 10) : 1" in result
    assert "Record<string, number>" in result


def test_react_state_generic_is_not_a_tag():
    old = "const [qa, setQa] = useState(null)"
    new = "const [qa, setQa] = useState<QAResult | null>(null)"
    assert _delimiter_parity_reason(old, new, "x.tsx") is None


def test_generic_arrow_and_comparisons_are_not_tags():
    for new in ("const id = <T,>(x: T) => x", "for (let i=0;i<n;i++) { a.push(x>0) }"):
        assert _delimiter_parity_reason("", new, "x.tsx") is None, new


def test_real_jsx_imbalance_is_still_caught():
    old = "  return (\n    <div>\n      <span>a</span>\n    </div>\n  )"
    new = "  return (\n    <div>\n      <span>a</span>\n  )"
    reason = _delimiter_parity_reason(old, new, "x.tsx")
    assert reason and "tag <div>" in reason


def test_jsx_after_return_paren_and_arrow_still_counts():
    old = "{items.map(i => (\n  <li key={i}>x</li>\n))}"
    new = "{items.map(i => (\n  <li key={i}>x\n))}"
    assert _delimiter_parity_reason(old, new, "x.tsx")

