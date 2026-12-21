"""Simulation of how a model's ``symbol`` label is resolved, on this repo's own files.

The resolver gets a label from the model and must decide which symbol (if any) it
names. This module builds that situation at scale from real data:

* every file in the repo that the parser can read (frontend, backend, desktop),
* every real symbol in those files,
* labels generated from each symbol the way a model writes them: the exact name, a
  phrase around it, ``file::symbol``, a typo, a shortened form, and also the labels
  that must NOT resolve to a symbol: the bare file path, a new name that resembles an
  existing one, and generic words.

The truth for each label is known by construction, so a wrong pick is counted, not
judged. ``legacy_fuzzy_find_symbol`` is a frozen copy of the matcher as it was before
this work, so the improvement is a measured comparison and stays reproducible.

Run it:  ``cd backend && .venv/bin/python tests/symbol_match_sim.py``
"""
from __future__ import annotations

import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

_REPO = _BACKEND.parent
_EXTENSIONS = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs"}
_SKIP = ("node_modules", ".venv", "/dist/", "/build/", "/tests/", "/.git/", "vendor", "__pycache__")


# ── the matcher as it was before this work (frozen for comparison) ──────────────

def legacy_fuzzy_find_symbol(smap, symbol_name: str, filename: str = ""):
    """``_fuzzy_find_symbol`` exactly as it stood before the label-resolution fix."""
    if not smap or not smap.symbols or not symbol_name:
        return None, None
    sn = symbol_name
    sn_lower = sn.lower()
    for s in smap.symbols:
        if getattr(s, "full_path", "") == sn:
            return s, "exact"
    for s in smap.symbols:
        if getattr(s, "name", "") == sn:
            return s, "exact_name"
    for s in smap.symbols:
        if getattr(s, "full_path", "").lower() == sn_lower:
            return s, "case_insensitive"
        if getattr(s, "name", "").lower() == sn_lower:
            return s, "case_insensitive"
    sub_candidates = []
    for s in smap.symbols:
        fp = getattr(s, "full_path", "").lower()
        nm = getattr(s, "name", "").lower()
        size = getattr(s, "end_line", 0) - getattr(s, "start_line", 0)
        if sn_lower in fp or sn_lower in nm:
            sub_candidates.append((size, s, "substring_in_symbol"))
        elif fp in sn_lower or nm in sn_lower:
            sub_candidates.append((size, s, "symbol_in_request"))
    if sub_candidates:
        sub_candidates.sort(key=lambda x: x[0])
        _, sym, method = sub_candidates[0]
        return sym, method

    def _tokens(name: str) -> set:
        parts = re.sub(r"([A-Z])", r"_\1", name).replace("-", "_").lower().split("_")
        return {p for p in parts if len(p) >= 3}

    sn_tokens = _tokens(sn)
    if sn_tokens:
        token_candidates = []
        for s in smap.symbols:
            sym_tokens = _tokens(getattr(s, "name", ""))
            overlap = sn_tokens & sym_tokens
            if overlap:
                size = getattr(s, "end_line", 0) - getattr(s, "start_line", 0)
                token_candidates.append((len(overlap), -size, s))
        if token_candidates:
            token_candidates.sort(key=lambda x: (-x[0], x[1]))
            return token_candidates[0][2], "token_overlap"
    sn_chars = set(sn_lower)
    best_ratio, best_sym = 0.0, None
    for s in smap.symbols:
        nm = getattr(s, "name", "").lower()
        if len(nm) < 3:
            continue
        ratio = len(sn_chars & set(nm)) / max(len(sn_lower), len(nm))
        if ratio > best_ratio:
            best_ratio, best_sym = ratio, s
    if best_sym and best_ratio >= 0.70:
        return best_sym, f"char_similarity({best_ratio:.0%})"
    return None, None


# ── the corpus ───────────────────────────────────────────────────────────────────

@dataclass
class SourceFile:
    path: str          # repo-relative, as a model would see it
    smap: object
    symbols: list
    text: str = ""


def load_corpus(limit: int | None = None) -> list[SourceFile]:
    from services.ast_parser import ASTParser

    parser = ASTParser()
    out: list[SourceFile] = []
    for directory, _dirs, names in sorted(os.walk(_REPO)):
        norm = directory.replace("\\", "/") + "/"
        if any(skip in norm for skip in _SKIP):
            continue
        for name in sorted(names):
            if os.path.splitext(name)[1] not in _EXTENSIONS:
                continue
            full = os.path.join(directory, name)
            try:
                text = Path(full).read_text(encoding="utf-8")
                smap = parser.parse(text, full)
            except Exception:
                continue
            if smap and smap.symbols:
                rel = os.path.relpath(full, _REPO).replace("\\", "/")
                out.append(SourceFile(rel, smap, list(smap.symbols), text))
    return out[:limit] if limit else out


# ── labels ───────────────────────────────────────────────────────────────────────

@dataclass
class Case:
    kind: str
    label: str
    file: SourceFile
    truth: frozenset          # acceptable full_paths; empty means "no symbol" (file-level or new)
    note: str = ""


def _tokens(name: str) -> list[str]:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    return [t for t in re.split(r"[_\-]+", spaced) if t]


def _join_like(original: str, tokens: list[str]) -> str:
    if "_" in original:
        return "_".join(t.lower() if original.islower() else t for t in tokens)
    return tokens[0] + "".join(t[:1].upper() + t[1:] for t in tokens[1:])


_UNRELATED = ["the main component", "helper", "configuration", "utils", "the root", "default export",
              "constants", "types", "the handler", "setup code", "the page", "request logic"]
_NEW_WORDS = ["Activity", "Manager", "Controller", "Provider", "Factory", "Registry", "Tracker"]


def _whole_words(text: str) -> set:
    return {w.lower() for w in re.findall(r"[A-Za-z_$][\w$]*", text)}


def make_cases(corpus: list[SourceFile]) -> list[Case]:
    from services.symbol_label import _normalized

    cases: list[Case] = []
    for f in corpus:
        by_name: dict[str, list] = defaultdict(list)
        for s in f.symbols:
            by_name[s.name].append(s)
        lower_names = Counter(s.name.lower() for s in f.symbols)
        all_names = {s.name for s in f.symbols} | {s.full_path for s in f.symbols}
        styled = {_normalized(s.name) for s in f.symbols}      # names that are one symbol in another style
        symbol_words = {s.name.lower() for s in f.symbols if len(s.name) >= 3}
        base = f.path.rsplit("/", 1)[-1]
        stem = base.rsplit(".", 1)[0]
        no_ext = f.path.rsplit(".", 1)[0]

        # A shortened, mistyped or invented name that is really another symbol in a different
        # naming style is not a guess about the first symbol, so it is not a case for these kinds.
        style_checked = ("abbrev_unique", "abbrev_ambiguous", "typo", "new_sibling")

        def add(kind, label, truth=(), note=""):
            if label and label not in all_names and (kind not in style_checked or _normalized(label) not in styled):
                cases.append(Case(kind, label, f, frozenset(truth), note))
            elif kind in ("exact_name", "full_path"):
                cases.append(Case(kind, label, f, frozenset(truth), note))

        for s in f.symbols:
            same = frozenset(x.full_path for x in by_name[s.name])
            add("exact_name", s.name, same)
            if s.full_path != s.name:
                add("full_path", s.full_path, {s.full_path})
            if lower_names[s.name.lower()] == 1 and s.name.lower() != s.name:
                add("case_changed", s.name.lower(), {s.full_path})
            if len(by_name[s.name]) == 1:
                for phrase in (f"the {s.name} function", f"{s.name} component",
                               f"update {s.name} to handle errors", f"{s.name}()"):
                    cases.append(Case("phrase", phrase, f, frozenset({s.full_path})))
                if len(s.name) >= 4 and lower_names[s.name.lower()] == 1 and s.name.lower() != s.name:
                    cases.append(Case("phrase_lower", f"the {s.name.lower()} function", f, frozenset({s.full_path})))
                for qualified in (f"{f.path}::{s.name}", f"{base}#{s.name}", f"{f.path}:{s.name}",
                                  f"{base} > {s.name}"):
                    cases.append(Case("file_qualified", qualified, f, frozenset({s.full_path})))
            toks = _tokens(s.name)
            if len(toks) >= 2 and len(by_name[s.name]) == 1 and not s.name.startswith("_"):
                other = ("_".join(t.lower() for t in toks) if "_" not in s.name
                         else toks[0].lower() + "".join(t.capitalize() for t in toks[1:]))
                if other != s.name and sum(1 for x in f.symbols if _normalized(x.name) == _normalized(other)) == 1:
                    add("style_changed", other, {s.full_path})
            if len(toks) >= 3 and len(by_name[s.name]) == 1:
                short = _join_like(s.name, toks[:-1])
                holders = [x for x in f.symbols if x.name.lower().startswith(short.lower())]
                if short not in all_names:
                    if len(holders) == 1:
                        add("abbrev_unique", short, {s.full_path})
                    else:
                        add("abbrev_ambiguous", short, ())
            if len(s.name) >= 7 and len(by_name[s.name]) == 1:
                mid = len(s.name) // 2
                typo = s.name[:mid] + s.name[mid + 1] + s.name[mid] + s.name[mid + 2:]
                if typo != s.name and typo.lower() not in {n.lower() for n in all_names}:
                    add("typo", typo, {s.full_path})
            if len(toks) >= 2 and len(by_name[s.name]) == 1:
                for word in _NEW_WORDS[hash(s.name) % len(_NEW_WORDS):][:1]:
                    new_name = _join_like(s.name, toks[:-1] + [word if "_" not in s.name else word.lower()])
                    add("new_sibling", new_name, ())
        for path_label in {f.path, base, f"./{base}", no_ext, f"{f.path.rsplit('/', 1)[0]}/{stem}" if "/" in f.path else stem}:
            if path_label not in all_names and path_label.lower() not in {n.lower() for n in all_names}:
                cases.append(Case("path_only", path_label, f, frozenset()))
        for label in _UNRELATED:
            if label.lower() not in {n.lower() for n in all_names} and not (_whole_words(label) & symbol_words):
                cases.append(Case("unrelated", label, f, frozenset()))
    return cases


# ── scoring ──────────────────────────────────────────────────────────────────────

@dataclass
class Tally:
    n: int = 0
    correct: int = 0
    wrong: int = 0
    abstain: int = 0
    wrong_examples: list = field(default_factory=list)


def score(matcher, cases: list[Case]) -> dict[str, Tally]:
    tallies: dict[str, Tally] = defaultdict(Tally)
    for c in cases:
        picked, method = matcher(c.file.smap, c.label, c.file.path)
        t = tallies[c.kind]
        t.n += 1
        if picked is None:
            t.abstain += 1
        elif picked.full_path in c.truth:
            t.correct += 1
        else:
            t.wrong += 1
            if len(t.wrong_examples) < 6:
                t.wrong_examples.append((c.label, c.file.path, picked.full_path, method,
                                         picked.end_line - picked.start_line + 1))
    return tallies


KIND_ORDER = ["exact_name", "full_path", "case_changed", "style_changed", "phrase", "phrase_lower", "file_qualified",
              "abbrev_unique", "typo",
              "abbrev_ambiguous", "new_sibling", "unrelated", "path_only"]

# What each kind means for a wrong pick.
KIND_NOTE = {
    "exact_name": "label is the symbol's name",
    "full_path": "label is Class.method",
    "case_changed": "name in lower case",
    "style_changed": "handleSend <-> handle_send",
    "phrase_lower": "'the sidebar function' (lower case)",
    "phrase": "'the X function', 'X component', 'X()'",
    "file_qualified": "'file::X', 'file#X', 'file:X', 'file > X'",
    "abbrev_unique": "name minus its last word, one candidate",
    "typo": "two letters swapped",
    "abbrev_ambiguous": "shortened name, several candidates",
    "new_sibling": "a NEW name resembling an existing one",
    "unrelated": "generic words ('helper', 'utils')",
    "path_only": "the file path itself (file-level edit)",
}


def report(title: str, tallies: dict[str, Tally], show_wrong: int = 0) -> str:
    lines = [title, f"{'kind':<18}{'n':>7}{'correct':>9}{'wrong':>8}{'abstain':>9}   meaning"]
    total = Tally()
    for kind in KIND_ORDER:
        t = tallies.get(kind)
        if not t:
            continue
        pct = lambda x: f"{100 * x / t.n:5.1f}%"
        lines.append(f"{kind:<18}{t.n:>7}{pct(t.correct):>9}{pct(t.wrong):>8}{pct(t.abstain):>9}   {KIND_NOTE[kind]}")
        total.n += t.n
        total.correct += t.correct
        total.wrong += t.wrong
        total.abstain += t.abstain
        for ex in t.wrong_examples[:show_wrong]:
            lines.append(f"      wrong: {ex[0]!r} in {ex[1]} -> {ex[2]} ({ex[3]}, {ex[4]} lines)")
    lines.append(f"{'ALL':<18}{total.n:>7}{100 * total.correct / total.n:8.1f}%{100 * total.wrong / total.n:7.1f}%"
                 f"{100 * total.abstain / total.n:8.1f}%")
    return "\n".join(lines)


# ── edits that arrive with the code they point at ────────────────────────────────
#
# A label is a hint; the edit usually also carries ``old_code`` (text copied from the
# file) or line numbers. These cases give every symbol a real line from its own body
# behind a mangled label and ask whether the symbol that holds that line is found.

@dataclass
class AnchoredCase:
    kind: str
    label: str
    file: SourceFile
    truth: str | None        # full_path of the innermost symbol holding the anchor; None = outside all symbols
    old_code: str = ""
    start_line: int = 0


def _owner(f: SourceFile, line_no: int):
    hits = [s for s in f.symbols if s.start_line <= line_no <= s.end_line]
    return min(hits, key=lambda s: s.end_line - s.start_line) if hits else None


def make_anchored_cases(corpus: list[SourceFile]) -> list[AnchoredCase]:
    out: list[AnchoredCase] = []
    for f in corpus:
        lines = f.text.splitlines()
        base = f.path.rsplit("/", 1)[-1]
        all_names = {s.name for s in f.symbols}

        def unique(line_text: str) -> bool:
            return len(line_text.strip()) >= 14 and f.text.count(line_text.strip()) == 1

        for s in f.symbols:
            candidates = [n for n in range(s.start_line, min(s.end_line, len(lines)) + 1)
                          if _owner(f, n) is s and unique(lines[n - 1])]
            if not candidates:
                continue
            n = candidates[len(candidates) // 2]
            code = lines[n - 1].strip()
            toks = _tokens(s.name)
            labels = {
                "path": f.path,
                "basename": base,
                "unrelated": "helper",
                "new_sibling": _join_like(s.name, (toks[:-1] if len(toks) > 1 else toks) + ["Activity"])
                if len(toks) > 1 else s.name + "Activity",
            }
            if len(toks) >= 3:
                labels["abbrev"] = _join_like(s.name, toks[:-1])
            if len(s.name) >= 7:
                mid = len(s.name) // 2
                labels["typo"] = s.name[:mid] + s.name[mid + 1] + s.name[mid] + s.name[mid + 2:]
            others = [x for x in f.symbols if x is not s and not (x.start_line <= s.start_line and s.end_line <= x.end_line)
                      and not (s.start_line <= x.start_line and x.end_line <= s.end_line)
                      and sum(1 for y in f.symbols if y.name == x.name) == 1]
            if others:
                labels["other_symbol"] = others[len(s.name) % len(others)].name
            for kind, label in labels.items():
                if label in all_names and kind != "other_symbol":
                    continue
                out.append(AnchoredCase(f"{kind}+code", label, f, s.full_path, old_code=code))
                out.append(AnchoredCase(f"{kind}+lines", label, f, s.full_path, start_line=n))
        # The same text in unrelated symbols: the code cannot say which one, so nothing is guessed.
        seen: dict[str, list] = defaultdict(list)
        for n, text in enumerate(lines, 1):
            stripped = text.strip()
            owner = _owner(f, n)
            if len(stripped) >= 14 and owner is not None:
                seen[stripped].append(owner)
        for stripped, owners in seen.items():
            distinct = {id(o): o for o in owners}.values()
            unrelated = len(distinct) >= 2 and not any(
                a is not b and a.start_line <= b.start_line and b.end_line <= a.end_line
                for a in distinct for b in distinct)
            if unrelated:
                for kind, label in (("path", f.path), ("unrelated", "helper")):
                    out.append(AnchoredCase(f"{kind}+repeated", label, f, None, old_code=stripped))
        first = min((s.start_line for s in f.symbols), default=0)
        pre = [n for n in range(1, first) if n <= len(lines) and unique(lines[n - 1])]
        for n in pre[:2]:
            for kind, label in (("path", f.path), ("basename", base), ("unrelated", "helper")):
                out.append(AnchoredCase(f"{kind}+file_level", label, f, None, old_code=lines[n - 1].strip()))
    return out


def legacy_resolve_for_edit(smap, label, filename, old_code, start_line):
    """The old resolver: the old matcher, then its content / line rescue when the pick disagrees."""
    picked, _ = legacy_fuzzy_find_symbol(smap, label)
    if picked is None:
        return None
    size = lambda x: x.end_line - x.start_line
    if start_line:
        if picked.start_line <= start_line <= picked.end_line:
            return picked
        hits = [x for x in smap.symbols if x.start_line <= start_line <= x.end_line]
        return min(hits, key=size) if hits else picked
    needle = (old_code or "").strip()
    if needle and needle not in (picked.code or ""):
        hits = [x for x in smap.symbols if needle in (x.code or "")]
        if hits:
            return min(hits, key=lambda x: len(x.code or ""))
    return picked


def new_resolve_for_edit(smap, label, filename, old_code, start_line):
    from services.symbol_label import resolve_symbol_for_edit

    return resolve_symbol_for_edit(smap, label, filename, old_code, start_line, start_line).symbol


@dataclass
class AnchoredTally:
    n: int = 0
    correct: int = 0      # the innermost symbol holding the anchor (or no symbol, for a file-level edit)
    container: int = 0    # a symbol that holds it but is not the innermost
    wrong: int = 0        # a symbol that does not hold it, or a symbol for a file-level edit
    missed: int = 0       # no symbol although one holds the anchor


def score_anchored(resolver, cases: list[AnchoredCase]) -> dict[str, AnchoredTally]:
    tallies: dict[str, AnchoredTally] = defaultdict(AnchoredTally)
    for c in cases:
        picked = resolver(c.file.smap, c.label, c.file.path, c.old_code, c.start_line)
        t = tallies[c.kind]
        t.n += 1
        if c.truth is None:
            t.correct += picked is None
            t.wrong += picked is not None
        elif picked is None:
            t.missed += 1
        elif picked.full_path == c.truth:
            t.correct += 1
        else:
            truth = next((x for x in c.file.symbols if x.full_path == c.truth), None)
            if truth is not None and picked.start_line <= truth.start_line and truth.end_line <= picked.end_line:
                t.container += 1
            else:
                t.wrong += 1
    return tallies


def report_anchored(title: str, tallies: dict[str, AnchoredTally]) -> str:
    lines = [title, f"{'label + anchor':<24}{'n':>7}{'right':>8}{'container':>11}{'wrong':>8}{'missed':>8}"]
    total = AnchoredTally()
    for kind in sorted(tallies, key=lambda k: (k.split("+")[1], k)):
        t = tallies[kind]
        p = lambda x: f"{100 * x / t.n:6.1f}%"
        lines.append(f"{kind:<24}{t.n:>7}{p(t.correct):>8}{p(t.container):>11}{p(t.wrong):>8}{p(t.missed):>8}")
        for f in ("n", "correct", "container", "wrong", "missed"):
            setattr(total, f, getattr(total, f) + getattr(t, f))
    p = lambda x: f"{100 * x / total.n:6.1f}%"
    lines.append(f"{'ALL':<24}{total.n:>7}{p(total.correct):>8}{p(total.container):>11}{p(total.wrong):>8}{p(total.missed):>8}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    os.environ.setdefault("SURGICALAI_STATE_DIR", "/tmp/surgicalai-sim-state")
    os.environ.setdefault("DATABASE_URL", "")
    from services.pipeline import _fuzzy_find_symbol

    corpus = load_corpus()
    cases = make_cases(corpus)
    print(f"{len(corpus)} files, {sum(len(f.symbols) for f in corpus)} symbols, {len(cases)} labels\n")
    show = 3 if "--examples" in argv else 0
    print(report("BEFORE (matcher as it was)", score(legacy_fuzzy_find_symbol, cases), show))
    print()
    print(report("AFTER (current matcher)", score(_fuzzy_find_symbol_adapter(_fuzzy_find_symbol), cases), show))
    anchored = make_anchored_cases(corpus)
    print(f"\n{len(anchored)} edits that carry the code they point at\n")
    print(report_anchored("BEFORE (old matcher + its content/line rescue)", score_anchored(legacy_resolve_for_edit, anchored)))
    print()
    print(report_anchored("AFTER (name, then the code the edit points at)", score_anchored(new_resolve_for_edit, anchored)))
    return 0


def _fuzzy_find_symbol_adapter(fn):
    """The new matcher takes the file name as an optional third argument."""
    def call(smap, label, filename=""):
        try:
            return fn(smap, label, filename)
        except TypeError:
            return fn(smap, label)
    return call


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
