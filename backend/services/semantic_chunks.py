"""Split a source file into chunks for embedding. Pure: no I/O, no model."""
import hashlib
from dataclasses import dataclass

CHUNK_VERSION = 1          # bump to force a re-index when these rules change
MAX_LINES = 60
OVERLAP = 8
MAX_CHARS = 3000           # well inside a 2K-token context
CLASS_HEAD_LINES = 40
MAX_CHUNKS_PER_FILE = 400
MIN_MODULE_RUN = 5         # non-blank lines before loose code earns a chunk
MAX_AVG_LINE = 400         # above this a file is minified or generated


@dataclass(frozen=True)
class Chunk:
    start: int             # 1-based, inclusive
    last: int
    name: str              # SymbolInfo.full_path, or "" for module code
    kind: str
    text: str              # exactly what is embedded: header plus code
    digest: str


def _windows(lo, hi):
    step = MAX_LINES - OVERLAP
    a = lo
    while a <= hi:
        b = min(hi, a + MAX_LINES - 1)
        yield a, b
        if b >= hi:
            return
        a += step


def _make(path, lines, a, b, name, kind):
    head = f"{path}\n{kind} {name}".rstrip() + "\n"
    text = head + "\n".join(lines[a - 1:b])[:MAX_CHARS]
    return Chunk(a, b, name, kind, text, hashlib.sha1(text.encode("utf-8", "replace")).hexdigest())


def chunk_file(path, source, symbols):
    lines = source.splitlines()
    if not lines or sum(map(len, lines)) / len(lines) > MAX_AVG_LINE:
        return []
    covered = [False] * (len(lines) + 2)
    out = []
    for s in symbols:
        kind = s.symbol_type.value
        lo, hi = max(1, int(s.start_line)), min(len(lines), int(s.end_line))
        if hi < lo:
            continue
        if kind == "class":
            hi = min(hi, lo + CLASS_HEAD_LINES - 1)
        for a, b in _windows(lo, hi):
            out.append(_make(path, lines, a, b, s.full_path, kind))
        for n in range(lo, hi + 1):
            covered[n] = True
    run = None
    for n in range(1, len(lines) + 2):
        free = n <= len(lines) and not covered[n]
        if free and run is None:
            run = n
        elif not free and run is not None:
            a, b = run, n - 1
            run = None
            if sum(1 for ln in lines[a - 1:b] if ln.strip()) >= MIN_MODULE_RUN:
                for wa, wb in _windows(a, b):
                    out.append(_make(path, lines, wa, wb, "", "module"))
    out.sort(key=lambda c: (c.start, c.last))
    return out[:MAX_CHUNKS_PER_FILE]
