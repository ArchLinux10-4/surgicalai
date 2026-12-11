"""Chunker rules, driven by the real ASTParser symbols."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services import semantic_chunks as sc
from services.ast_parser import ASTParser
from services.semantic_chunks import MAX_CHARS, MAX_CHUNKS_PER_FILE, MAX_LINES, OVERLAP, chunk_file


def _chunks(source, name="m.py"):
    return chunk_file(name, source, ASTParser().parse(source, name).symbols)


def _body(chunk):
    """The code part of chunk.text (after the two header lines)."""
    return chunk.text.split("\n", 2)[2] if chunk.text.count("\n") >= 2 else ""


def _method(name, marker, lines=30):
    body = "".join(f"        x{i} = {i}  # {marker}{i}\n" for i in range(lines - 1))
    return f"    def {name}(self):\n{body}"


def test_a_big_class_contributes_only_its_head_and_methods_are_not_duplicated():
    src = "class Big:\n" + _method("a", "AAA") + _method("b", "BBB") + _method("c", "CCC")
    out = _chunks(src)
    classes = [c for c in out if c.kind == "class"]
    assert len(classes) == 1
    assert classes[0].last - classes[0].start + 1 <= sc.CLASS_HEAD_LINES
    # Method c starts at line 62, beyond the 40-line class head: its code lives in c's chunks only.
    holders = {c.name for c in out if "CCC5" in c.text}
    assert holders == {"Big.c"}
    # Method a is inside the head, so the class chunk and a's own chunk both carry it.
    assert {c.name for c in out if "AAA5" in c.text} == {"Big", "Big.a"}


def test_a_200_line_function_becomes_overlapping_windows_with_true_line_numbers():
    body = "".join(f"    v{i} = {i}\n" for i in range(199))
    src = "def long_one():\n" + body
    lines = src.splitlines()
    wins = [c for c in _chunks(src) if c.name == "long_one"]
    assert len(wins) > 1
    assert all(c.last - c.start + 1 <= MAX_LINES for c in wins)
    for prev, nxt in zip(wins, wins[1:]):
        assert prev.last - nxt.start + 1 == OVERLAP
    assert wins[0].start == 1 and wins[-1].last == 200
    for c in wins:
        assert _body(c).split("\n")[0] == lines[c.start - 1]


def test_loose_top_level_code_becomes_module_chunks_and_tiny_files_none():
    loose = "".join(f"setting_{i} = {i}\n" for i in range(30))
    mods = _chunks(loose, "script.py")
    assert mods and all(c.kind == "module" and c.name == "" for c in mods)
    assert _chunks("a = 1\nb = 2\nc = 3\n", "tiny.py") == []
    assert _chunks("", "empty.py") == []


def test_a_minified_file_is_skipped():
    src = "var a=" + "x" * 5000 + ";\nvar b=" + "y" * 5000 + ";\n"
    assert _chunks(src, "bundle.js") == []


def test_text_is_bounded_and_digests_are_stable_and_content_sensitive():
    fat = "def f():\n" + "".join(f"    s{i} = '{'z' * 90}'\n" for i in range(55))
    out = _chunks(fat)
    assert out and all(len(c.text.split("\n", 2)[2]) <= MAX_CHARS for c in out)
    again = _chunks(fat)
    assert [c.digest for c in out] == [c.digest for c in again]
    changed = _chunks(fat.replace("s3 =", "s3b ="))
    assert [c.digest for c in changed] != [c.digest for c in out]


def test_the_digest_covers_the_path_header_so_a_moved_file_re_embeds():
    src = "def f():\n    return 1\n" * 1
    a, b = _chunks(src, "a.py"), _chunks(src, "b.py")
    assert a and b and a[0].digest != b[0].digest


def test_never_more_than_the_per_file_cap():
    src = "".join(f"def f{i}():\n    return {i}\n\n" for i in range(MAX_CHUNKS_PER_FILE + 100))
    out = _chunks(src)
    assert len(out) == MAX_CHUNKS_PER_FILE


def test_mjs_style_javascript_parses_when_named_as_js():
    src = "export function startServer(port) {\n  return port;\n}\n"
    out = _chunks(src, "server.js")
    assert [c.name for c in out] == ["startServer"]
