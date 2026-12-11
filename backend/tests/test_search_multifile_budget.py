"""search_request over attached files returns more than one match per term.

It used to stop at the first match across every attached file. The cap that
replaced it is a count, so a generic term still cannot flood the context.
"""
from services.ast_parser import ASTParser
from services.pipeline.file_context import _resolve_search_multifile


def _build(files):
    parser = ASTParser()
    maps = {name: (parser.parse(text, name), {"filename": name}) for name, text in files.items()}
    return maps, dict(files)


def _search(files, term):
    maps, lookup = _build(files)
    return _resolve_search_multifile([term], maps, lookup)


def test_a_term_found_in_several_files_shows_each():
    files = {f"mod{i}.py": f"def f{i}():\n    return 'shared_marker'\n" for i in range(4)}
    out = _search(files, "shared_marker")
    assert out.count("GREP MATCH") == 4
    for name in files:
        assert name in out


def test_matches_per_term_and_per_file_are_bounded():
    files = {f"mod{i}.py": "\n".join(
        f"def f{i}_{j}():\n    return 'generic'\n" for j in range(10)) for i in range(30)}
    out = _search(files, "generic")
    # Exactly the cap, not "at most": the old code returned 1, which would
    # satisfy an upper bound and prove nothing about the new budget.
    assert out.count("GREP MATCH") == 12
    per_file = {name: out.count(f"[{name} ::") for name in files}
    assert max(per_file.values()) == 3
    assert sum(1 for n in per_file.values() if n) == 4


def test_a_pathological_file_stays_under_the_character_cap():
    huge = "\n".join("x = 'needle' + '" + "y" * 2000 + "'" for _ in range(600))
    out = _search({"big.py": huge}, "needle")
    # Each window here is about 83 KB, so the character cap keeps the first
    # and must say the others were dropped rather than silently losing them.
    assert len(out) < 140_000
    assert out.count("GREP MATCH") == 1
    assert "more match(es) omitted" in out


def test_no_enclosing_symbol_does_not_repeat_overlapping_windows():
    text = "\n".join(f"line {i} needle" for i in range(1, 30))
    out = _search({"notes.txt": text}, "needle")
    assert out.count("GREP MATCH") == 1


def test_absent_term_still_says_not_found():
    out = _search({"a.py": "def a():\n    pass\n"}, "nope_nothing")
    assert "NOT FOUND: 'nope_nothing'" in out


def test_symbol_name_match_still_replaces_grep_in_that_file():
    out = _search({"a.py": "def target():\n    return 1\n\ndef other():\n    return target()\n"}, "target")
    assert "SYMBOL MATCH" in out
    assert "GREP MATCH" not in out
