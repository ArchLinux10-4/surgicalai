"""Mermaid diagram rules, linting, and native show_diagram schema."""
from __future__ import annotations

import re

DIAGRAM_TYPES = (
    "flowchart",
    "graph",
    "sequenceDiagram",
    "classDiagram",
    "stateDiagram-v2",
    "erDiagram",
)
MAX_NODES = 15
MAX_CHARS = 4000

DIAGRAM_RULES = (
    "DIAGRAMS: when the user asks for a diagram or flowchart, or a flow spans 3 or more "
    "components, answer with ONE ```mermaid block. flowchart TD or LR for flows, "
    "sequenceDiagram for request/response, classDiagram for types, erDiagram for tables. "
    "Use real file and symbol names from code you have read. At most 12 nodes. "
    'Put every label in double quotes, for example A["parse(input)"]. '
    "No HTML. Never draw ASCII art."
)

_FENCE_RE = re.compile(r"```mermaid[^\n]*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_HEADER_RE = re.compile(
    r"^\s*(flowchart|graph|sequenceDiagram|classDiagram|stateDiagram-v2|erDiagram)\b",
    re.MULTILINE | re.IGNORECASE,
)
_NODE_RE = re.compile(
    r"\b([A-Za-z][\w-]*)\s*[\[\(\{]",
)
_LABEL_BRACKET_RE = re.compile(r"\[([^\]\"]{0,200})\]")
_LABEL_PAREN_RE = re.compile(r"\(([^)\"]{0,200})\)")


def extract_mermaid_fences(text: str) -> list[str]:
    if not text:
        return []
    return [(m.group(1) or "").strip() for m in _FENCE_RE.finditer(text)]


def _count_nodes(source: str) -> int:
    return len(_NODE_RE.findall(source))


def _label_problems(source: str) -> list[str]:
    problems = []
    for match in _LABEL_BRACKET_RE.finditer(source):
        label = match.group(1)
        if ":" in label or "(" in label or ")" in label or "<" in label or ">" in label:
            problems.append(f"Bracket label must be quoted: [{label}]")
    for match in _LABEL_PAREN_RE.finditer(source):
        label = match.group(1)
        if label.strip() and not label.strip().startswith('"'):
            problems.append(f"Parenthesis label must be quoted: ({label})")
    return problems


def _balance_problems(source: str) -> list[str]:
    problems = []
    stack = []
    pairs = {"(": ")", "[": "]", "{": "}"}
    closes = {v: k for k, v in pairs.items()}
    in_str = False
    esc = False
    for ch in source:
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch in pairs:
            stack.append(ch)
        elif ch in closes:
            if not stack or stack[-1] != closes[ch]:
                problems.append("Unbalanced brackets or parentheses in diagram.")
                break
            stack.pop()
    if not problems and stack:
        problems.append("Unbalanced brackets or parentheses in diagram.")
    if source.count('"') % 2 == 1:
        problems.append("Unclosed double quote in diagram.")
    return problems


def lint_mermaid(source: str) -> list[str]:
    src = (source or "").strip()
    if not src:
        return ["Diagram source is empty."]
    if len(src) > MAX_CHARS:
        return [f"Diagram exceeds {MAX_CHARS} characters."]
    if not _HEADER_RE.search(src):
        return [
            "Diagram must start with a recognized header: "
            + ", ".join(DIAGRAM_TYPES)
            + ".",
        ]
    problems: list[str] = []
    node_count = _count_nodes(src)
    if node_count > MAX_NODES:
        problems.append(f"Too many nodes ({node_count}); use at most {MAX_NODES}.")
    problems.extend(_label_problems(src))
    problems.extend(_balance_problems(src))
    if "<script" in src.lower():
        problems.append("HTML script tags are not allowed.")
    return problems


def render_fence(title: str, source: str) -> str:
    title_line = f"%% title: {(title or 'Diagram').strip()[:120]}\n"
    body = (source or "").strip()
    return f"```mermaid\n{title_line}{body}\n```"


def show_diagram_schema() -> dict:
    return {
        "type": "function",
        "function": {
            "name": "show_diagram",
            "description": (
                "Draw a Mermaid diagram for the user. Call after you have read enough "
                "code to name real files and symbols. The diagram is shown in chat; "
                "put labels in double quotes and keep at most 12 nodes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": list(DIAGRAM_TYPES),
                        "description": "Diagram type.",
                    },
                    "title": {"type": "string", "description": "Short title for the diagram."},
                    "mermaid": {
                        "type": "string",
                        "description": "Full Mermaid source including the header line.",
                    },
                },
                "required": ["mermaid"],
            },
        },
    }


def trim_keep_fences(text: str, limit: int, grace: int = 3000) -> str:
    """Truncate text for history, keeping whole mermaid fences when possible."""
    raw = text or ""
    if len(raw) <= limit:
        return raw
    cut = raw[:limit]
    open_idx = cut.rfind("```mermaid")
    if open_idx < 0:
        return cut
    close_idx = raw.find("```", open_idx + 10)
    if close_idx < 0:
        return cut[:open_idx].rstrip()
    end = close_idx + 3
    if end <= limit + grace:
        return raw[:end]
    return cut[:open_idx].rstrip()


def log_diagram_lint(text, dlog, session_id="", user_id="", mode=""):
    """Log lint results for each fence in final assistant text (no retry)."""
    if dlog is None:
        return
    for i, src in enumerate(extract_mermaid_fences(text or "")):
        errs = lint_mermaid(src)
        try:
            dlog(
                "diagram_lint",
                session_id=session_id,
                user_id=user_id,
                mode=mode,
                fence_index=i,
                ok=not errs,
                errors=errs[:8],
                chars=len(src),
            )
        except Exception:
            pass