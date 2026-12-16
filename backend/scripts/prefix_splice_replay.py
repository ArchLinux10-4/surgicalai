"""Replay prefix edits over this repo's own functions and check the tail survives.

A model often gives ``old_code`` as the first few lines of a symbol and ``new_code`` as those
lines changed. The splice must replace only those lines and keep everything after them. Session
73d118c3 lost 2,800 of a function's 3,280 characters this way: the splice read ``new_code`` as a
whole-function rewrite and replaced the symbol with it.

For each sampled symbol this builds a prefix edit that cannot lose anything on purpose (the
original lines plus one added line), runs the real ``_apply_snippet_to_symbol``, and expects

    result == new_code + (the symbol after old_code)

Variants:
  comment   the added line has no brackets
  brace     the added line has a ``}`` / ``)`` inside it, as real edits do (template literals,
            dict literals, calls)
  rewrite   old_code is the same short prefix but new_code is the WHOLE symbol with one line
            added (a model that anchors on the first lines and re-emits everything). The result
            must be new_code alone: no tail kept twice.

Usage (from backend/):  python scripts/prefix_splice_replay.py
Exit 1 when any edit loses its tail.
"""
import argparse
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

os.environ.setdefault("SURGICALAI_STATE_DIR", "/tmp/surgicalai-replay-state")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

SKIP_DIRS = {"node_modules", ".venv", "venv", "dist", "build", ".git", "__pycache__", "tests", "test"}
EXTS = (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs")
MAX_FILE_BYTES = 400_000
ADDED = {
    "comment": {".py": "# replay", "default": "// replay"},
    "brace": {".py": 'zz_replay = {"a": (1, 2)}', "default": "const zzReplay = { a: (1, 2) }"},
}


def _files(bases):
    for base in bases:
        for path in sorted((ROOT / base).rglob("*")):
            if path.suffix not in EXTS or any(
                part in SKIP_DIRS or part.startswith(".venv") for part in path.parts
            ):
                continue
            if path.name.endswith((".test.ts", ".test.tsx", ".d.ts")):
                continue
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
            yield path


def _prefix(symbol_code):
    """The first third of the symbol's lines (at least one), cut on a line boundary."""
    lines = symbol_code.splitlines(keepends=True)
    if len(lines) < 3:
        return None
    take = max(1, len(lines) // 3)
    old = "".join(lines[:take]).rstrip("\n")
    if not old.strip() or symbol_code.count(old) != 1 or not symbol_code.startswith(old):
        return None
    return old


def _added_line(old, variant, ext):
    last = old.splitlines()[-1]
    indent = last[: len(last) - len(last.lstrip())]
    if ext == ".py" and last.rstrip().endswith(":"):
        indent += "    "
    return indent + ADDED[variant].get(ext, ADDED[variant]["default"])


def _sample(symbols, n):
    usable = [s for s in symbols if (s.code or "").count("\n") >= 2 and s.code.strip()]
    if len(usable) <= n:
        return usable
    step = len(usable) / n
    return [usable[int(i * step)] for i in range(n)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-file", type=int, default=6)
    ap.add_argument("--limit", type=int, default=600, help="max files")
    ap.add_argument("--show", type=int, default=12)
    ap.add_argument("--bases", nargs="*", default=["backend", "frontend/src", "desktop/src"])
    args = ap.parse_args()

    from services.ast_parser import ASTParser
    from services.pipeline.snippet_apply import _apply_snippet_to_symbol

    parser = ASTParser()
    counts = defaultdict(lambda: defaultdict(int))
    losses = []
    refusals = []
    files = 0
    t0 = time.time()

    for path in _files(args.bases):
        if files >= args.limit:
            break
        rel = str(path.relative_to(ROOT))
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            symbols = list(getattr(parser.parse(text, rel), "symbols", None) or [])
        except Exception:
            continue
        names = [s.full_path for s in symbols]
        picks = _sample([s for s in symbols if names.count(s.full_path) == 1], args.per_file)
        if not picks:
            continue
        files += 1
        for sym in picks:
            old = _prefix(sym.code)
            if old is None:
                continue
            for variant in ("comment", "brace", "rewrite"):
                if variant == "rewrite":
                    new = old + "\n" + _added_line(old, "comment", path.suffix) + sym.code[len(old):]
                    expected = new
                else:
                    new = old + "\n" + _added_line(old, variant, path.suffix)
                    expected = new + sym.code[len(old):]
                try:
                    got, ok, reason = _apply_snippet_to_symbol(sym.code, old, new, rel)
                except Exception as exc:  # a crash is a result too
                    got, ok, reason = None, False, f"exception: {exc}"
                bucket = counts[variant]
                bucket["n"] += 1
                if ok and got == expected:
                    bucket["kept_tail"] += 1
                elif ok and got is not None and variant == "rewrite":
                    bucket["DUPLICATED"] += 1
                    losses.append((rel, sym.full_path, variant, len(sym.code), len(old), len(got), reason))
                elif ok and got is not None and len(got) < len(expected) - 20:
                    bucket["TAIL LOST"] += 1
                    losses.append((rel, sym.full_path, variant, len(sym.code), len(old), len(got), reason))
                elif not ok:
                    bucket["refused"] += 1
                    refusals.append((rel, sym.full_path, variant, (reason or "")[:110]))
                else:
                    bucket["other"] += 1

    print(f"files={files} in {time.time() - t0:.0f}s")
    for variant, bucket in counts.items():
        print(
            f"{variant:8} n={bucket['n']:5}  kept_tail={bucket['kept_tail']:5}  "
            f"TAIL LOST={bucket['TAIL LOST']:4}  DUPLICATED={bucket['DUPLICATED']:4}  "
            f"refused={bucket['refused']:4}  other={bucket['other']:3}"
        )
    for rel, name, variant, sym_len, old_len, got_len, reason in losses[: args.show]:
        print(f"  LOST [{variant}] {rel} :: {name}  symbol={sym_len} old={old_len} -> result={got_len}  ({reason[:80]})")
    for rel, name, variant, reason in refusals[: args.show]:
        print(f"  REFUSED [{variant}] {rel} :: {name}  ({reason})")
    return 1 if losses else 0


if __name__ == "__main__":
    raise SystemExit(main())
