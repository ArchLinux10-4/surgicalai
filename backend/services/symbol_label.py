"""Which symbol does the model's ``symbol`` label name, if any?

The label is a hint, not evidence. The system prompt tells the model to put the
*filename* in ``symbol`` for a file-level edit (an import, a module constant), so a
file path is a normal label and never names a symbol. Everything else is matched by
name only when the name is unambiguous. When the name cannot decide, the code the
edit points at (``old_code`` or line numbers) does.

The matcher used to pick a symbol for almost any string. On this repo's own files, a
bare file path resolved to an unrelated symbol 47% of the time, a NEW name that
resembled an existing one resolved to the existing symbol 94% of the time, and
"the executemany function" resolved to ``execute`` because the smaller symbol won.
A wrong pick is not harmless: an edit with no anchor replaces the whole symbol it was
matched to. See ``tests/symbol_match_sim.py`` for the measurement.

Rules:

* A file path names a file-level edit. ``file::symbol`` and ``file.ext symbol`` name
  ``symbol``.
* Exact name, then case-insensitive, then the same name in another naming style.
* ``A.b`` means the nearest indexed ancestor (``A``) or the indexed name after the
  qualifier (``b``); both indexed means ambiguous.
* A phrase ("the X function") names ``X`` only when ``X`` appears as a whole word.
* Several candidates, or none: no answer. The caller asks the code, then the model.
* No similarity guessing: a shortened name, a typo, or a name that shares words with an
  existing one is not the existing symbol.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

# Extensions that make `name.ext` a file, not a member. `Sidebar.tsx` is a file even when
# a symbol called `Sidebar` exists.
FILE_EXTENSIONS = frozenset(
    "py pyi js jsx mjs cjs ts tsx mts cts json jsonc yaml yml toml md mdx html htm css scss sass less "
    "vue svelte sql txt csv xml ini cfg lock sh".split()
)

_FILE_NAME = re.compile(r"^[\w.\-@+]*[\w\-@+]\.(?P<ext>[A-Za-z0-9]+)$")
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_ARGS_AT_END = re.compile(r"\s*\([^()]*\)\s*$")

# `file::symbol`, `file#symbol`, `file -> symbol`, `file > symbol`, `file.ext:symbol`, `file.ext symbol`
_QUALIFIED = (
    re.compile(r"^(?P<file>.+?)\s*(?:::|->|#)\s*(?P<sym>\S.*)$"),
    re.compile(r"^(?P<file>\S+)\s+>\s+(?P<sym>\S.*)$"),
    re.compile(r"^(?P<file>\S+\.[A-Za-z0-9]+):(?P<sym>[A-Za-z_$][\w$.]*)$"),
    re.compile(r"^(?P<file>\S+\.[A-Za-z0-9]+)\s+(?P<sym>[A-Za-z_$][\w$.]*)$"),
)

# A name this short is only trusted when the label spells it exactly.
_MIN_CI_WORD = 4


@dataclass(frozen=True)
class LabelResolution:
    symbol: object = None
    method: Optional[str] = None
    # Why there is no symbol: "file_label", "ambiguous", "no_match"; or how it was found.
    reason: str = ""
    candidates: tuple = ()
    by_anchor: bool = False

    @property
    def found(self) -> bool:
        return self.symbol is not None


def _basename(path: str) -> str:
    return (path or "").replace("\\", "/").rsplit("/", 1)[-1]


def _clean(label: str) -> str:
    text = (label or "").strip().strip("`'\"").strip()
    text = _ARGS_AT_END.sub("", text).strip().rstrip(";,:").strip()
    return text


def looks_like_file_label(label: str, filename: str = "") -> bool:
    """True when the label names a file: a path, the file's own name, or ``name.ext``."""
    text = _clean(label)
    if not text:
        return False
    if "/" in text or "\\" in text:
        return True
    low = text.lower()
    if filename and low in (filename.lower(), _basename(filename).lower()):
        return True
    if not re.search(r"\s", text):
        match = _FILE_NAME.match(text)
        if match and match.group("ext").lower() in FILE_EXTENSIONS:
            return True
    return False


def _split_qualified(text: str, filename: str) -> Optional[str]:
    """The symbol part of ``file::symbol`` style labels, or None."""
    for pattern in _QUALIFIED:
        match = pattern.match(text)
        if match and looks_like_file_label(match.group("file"), filename):
            return _clean(match.group("sym"))
    return None


def _normalized(name: str) -> str:
    """The name without word separators or case, so `handleSend` equals `handle_send`.

    Leading and trailing underscores stay: `_foo` is private and `foo` is a different
    symbol (often the public one that wraps it).
    """
    match = re.match(r"^(_*)(.*?)(_*)$", name or "")
    lead, core, tail = match.groups()
    return lead + re.sub(r"[_\-\s]", "", core).lower() + tail


def _only(candidates: list, method: str) -> LabelResolution:
    unique = list({id(s): s for s in candidates}.values())
    if len(unique) == 1:
        return LabelResolution(unique[0], method)
    if unique:
        return LabelResolution(None, None, "ambiguous", tuple(unique))
    return LabelResolution(None, None, "no_match")


def resolve_symbol_label(smap, symbol_name: str, filename: str = "") -> LabelResolution:
    """The symbol a label names, or none. Never guesses by similarity."""
    symbols = list(getattr(smap, "symbols", None) or [])
    text = _clean(symbol_name)
    if not symbols or not text:
        return LabelResolution(None, None, "no_match")

    # An exact spelling of an indexed symbol always wins, even `Response.json`.
    for s in symbols:
        if getattr(s, "full_path", "") == text:
            return LabelResolution(s, "exact")
    for s in symbols:
        if getattr(s, "name", "") == text:
            return LabelResolution(s, "exact_name")

    qualified = False
    part = _split_qualified(text, filename)
    if part:
        text, qualified = part, True
    elif looks_like_file_label(text, filename):
        return LabelResolution(None, None, "file_label")
    note = "qualified" if qualified else ""

    def done(res: LabelResolution) -> LabelResolution:
        if res.found and note:
            return LabelResolution(res.symbol, res.method, note, res.candidates, res.by_anchor)
        return res

    if qualified:  # the symbol part may itself be spelled exactly
        for s in symbols:
            if getattr(s, "full_path", "") == text:
                return done(LabelResolution(s, "exact"))
        for s in symbols:
            if getattr(s, "name", "") == text:
                return done(LabelResolution(s, "exact_name"))
    low = text.lower()
    for s in symbols:
        if getattr(s, "full_path", "").lower() == low or getattr(s, "name", "").lower() == low:
            return done(LabelResolution(s, "case_insensitive"))

    if re.fullmatch(r"[\w$]+", text):
        key = _normalized(text)
        same_style = [s for s in symbols if _normalized(getattr(s, "name", "")) == key]
        if same_style:
            return done(_only(same_style, "normalized_name"))
        if filename and low == _basename(filename).rsplit(".", 1)[0].lower():
            return LabelResolution(None, None, "file_label")  # the file's own name, not a symbol
        return LabelResolution(None, None, "no_match")

    if re.fullmatch(r"[\w$]+(?:\.[\w$]+)+", text):
        parts = text.split(".")
        by_path = {getattr(s, "full_path", ""): s for s in symbols}
        by_name: dict = {}
        for s in symbols:
            by_name.setdefault(getattr(s, "name", ""), []).append(s)

        def indexed(path: str):
            if path in by_path:
                return [by_path[path]]
            named = by_name.get(path, [])
            return named if len(named) == 1 else []

        ancestor = next((hit for i in range(len(parts) - 1, 0, -1)
                         if (hit := indexed(".".join(parts[:i])))), [])
        suffix = next((hit for i in range(1, len(parts))
                       if (hit := indexed(".".join(parts[i:])))), [])
        found = list({id(s): s for s in ancestor + suffix}.values())
        if len(found) == 1:
            return done(LabelResolution(found[0], "dotted_ancestor" if ancestor else "dotted_suffix"))
        if found:
            return LabelResolution(None, None, "ambiguous", tuple(found))
        return LabelResolution(None, None, "no_match")

    words = set(_IDENT.findall(text))
    hit = [s for s in symbols if getattr(s, "name", "") in words]
    if hit:
        return done(_only(hit, "word_in_label"))
    lower_words = {w.lower() for w in words}
    hit = [s for s in symbols
           if len(getattr(s, "name", "")) >= _MIN_CI_WORD and s.name.lower() in lower_words]
    if hit:
        return done(_only(hit, "word_in_label_ci"))
    return LabelResolution(None, None, "no_match")


def _contains(outer, inner) -> bool:
    return outer.start_line <= inner.start_line and inner.end_line <= outer.end_line


def _tightest(hits: list):
    """The innermost symbol among hits that nest, or None when they are unrelated."""
    if not hits:
        return None
    best = min(hits, key=lambda s: (s.end_line - s.start_line, len(getattr(s, "code", "") or "")))
    if all(_contains(other, best) for other in hits if other is not best):
        return best
    return None


def resolve_symbol_by_anchor(smap, old_code: str = "", edit_start_line=None, edit_end_line=None,
                             candidates: Iterable = ()) -> LabelResolution:
    """The symbol that holds the code the edit points at.

    ``old_code`` is text the model copied, so it is the stronger evidence; the line
    numbers are the backup. When both point at different symbols the edit is
    ambiguous. Returns none for code that lies outside every symbol (imports, module
    statements): that is a file-level edit.
    """
    pool = list(candidates) or list(getattr(smap, "symbols", None) or [])
    by_content = None
    content_hits: list = []
    needle = (old_code or "").strip()
    if needle:
        content_hits = [s for s in pool if needle in (getattr(s, "code", "") or "")]
        by_content = _tightest(content_hits)
    by_line = None
    try:
        line = int(edit_start_line) if edit_start_line else 0
    except (TypeError, ValueError):
        line = 0
    if line:
        by_line = _tightest([s for s in pool if s.start_line <= line <= s.end_line])
    if by_content is not None and by_line is not None and by_content is not by_line:
        return LabelResolution(None, None, "anchors_disagree", (by_content, by_line), True)
    chosen, method = (by_content, "anchor_content") if by_content is not None else (by_line, "anchor_lines")
    if chosen is None:
        if content_hits:  # the same text sits in unrelated symbols: do not guess
            return LabelResolution(None, None, "ambiguous_anchor", tuple(content_hits), True)
        return LabelResolution(None, None, "no_symbol_at_anchor", (), True)
    return LabelResolution(chosen, method, "", (), True)


def resolve_symbol_for_edit(smap, symbol_name: str, filename: str = "", old_code: str = "",
                            edit_start_line=None, edit_end_line=None,
                            verify_named: bool = True) -> LabelResolution:
    """Resolve by name; where the name cannot decide, by the code the edit points at.

    With ``verify_named`` a name that disagrees with the code loses to the code: the code
    is text the model copied. A name that names a symbol *around* the code is fine; editing
    a class by naming the class is the same edit as naming the method inside it. The
    pipeline passes ``verify_named=False`` because its resolution cascade already arbitrates
    a named symbol against stale line numbers and missing old_code.
    """
    named = resolve_symbol_label(smap, symbol_name, filename)

    def by_anchor() -> LabelResolution:
        hit = resolve_symbol_by_anchor(smap, old_code, edit_start_line, edit_end_line, named.candidates)
        if not hit.found and named.candidates:  # the label's candidates were only a hint
            hit = resolve_symbol_by_anchor(smap, old_code, edit_start_line, edit_end_line)
        return hit

    if named.found:
        if not verify_named:
            return named
        anchored = by_anchor()
        if (anchored.found and anchored.symbol is not named.symbol
                and not _contains(named.symbol, anchored.symbol)):
            return LabelResolution(anchored.symbol, anchored.method, "label_disagrees_with_code",
                                   (named.symbol,), True)
        return named
    anchored = by_anchor()
    if anchored.found:
        return LabelResolution(anchored.symbol, anchored.method, named.reason, named.candidates, True)
    # The code being ambiguous explains more than the label naming nothing.
    reason = (anchored.reason if anchored.reason in ("ambiguous_anchor", "anchors_disagree")
              else named.reason or anchored.reason)
    return LabelResolution(None, None, reason, anchored.candidates or named.candidates, True)
