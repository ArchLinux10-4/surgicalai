from services.diagram_spec import (
    extract_mermaid_fences,
    lint_mermaid,
    trim_keep_fences,
)


def test_lint_accepts_simple_flowchart():
    src = 'flowchart TD\n  A["start"] --> B["end"]'
    assert lint_mermaid(src) == []


def test_lint_rejects_missing_header():
    assert any("header" in e.lower() for e in lint_mermaid("A --> B"))


def test_lint_rejects_unquoted_paren_label():
    errs = lint_mermaid("flowchart TD\n  A(start) --> B")
    assert any("quoted" in e.lower() for e in errs)


def test_extract_mermaid_fences():
    text = "Hi\n```mermaid\nflowchart TD\n  A-->B\n```\nBye"
    assert len(extract_mermaid_fences(text)) == 1


def test_trim_keep_fences_extends_to_close():
    fence = "```mermaid\nflowchart TD\n  A-->B\n```"
    body = ("x" * 3900) + "\n" + fence
    out = trim_keep_fences(body, 4000)
    assert fence in out


def test_trim_keep_fences_drops_open_fence():
    body = ("x" * 3990) + "\n```mermaid\nflowchart TD\n  A"
    out = trim_keep_fences(body, 4000)
    assert "```mermaid" not in out