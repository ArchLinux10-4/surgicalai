"""Measure the preflight gate on this repo's own source files.

Why: the gate holds an agent's edit when it introduces an error. Turning that on is only
safe if (a) it stays silent on edits that are valid and (b) it catches edits that are not.
This replays both kinds of edit over real code and prints the counts.

For each sampled symbol in each file:
  valid_identity   new_code is the symbol exactly as it is          -> expect 0 problems
  valid_anchored   old_code/new_code swap one line for itself        -> expect 0 problems
  valid_comment    the symbol plus one trailing comment line         -> expect 0 problems
  broken_syntax    the symbol plus one line that cannot parse         -> expect >= 1 problem
  broken_name      (Python) the symbol plus a call to a missing name -> expect >= 1 problem

Usage (from backend/):
  SURGICALAI_STATE_DIR="$(mktemp -d)" DATABASE_URL= .venv/bin/python scripts/preflight_replay.py \
      [--per-file 4] [--limit 400] [--show-failures 15]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

SKIP_DIRS = {"node_modules", ".venv", "venv", "dist", "build", ".git", "__pycache__", "tests", "test"}
EXTS = (".py", ".ts", ".tsx", ".js", ".jsx")
MAX_FILE_BYTES = 400_000
# One line that is a syntax error in every position these files put it (inside a body or at
# file level), so a miss means the gate missed it, not that the "broken" edit was valid.
BAD_LINE = {".py": "zz_broken = (1,", ".ts": "const zz_broken = (;", ".tsx": "const zz_broken = (;",
            ".js": "const zz_broken = (;", ".jsx": "const zz_broken = (;"}
COMMENT = {".py": "# preflight replay", ".ts": "// preflight replay", ".tsx": "// preflight replay",
           ".js": "// preflight replay", ".jsx": "// preflight replay"}


def _files():
    for base in ("backend", "frontend/src"):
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


def _edit(filename, symbol, **fields):
    body = {"filename": filename, "symbol": symbol, "description": "replay"}
    body.update(fields)
    return json.dumps(body)


def _sample(symbols, n):
    """Spread the sample over the file instead of taking the first n."""
    usable = [s for s in symbols if (s.code or "").count("\n") >= 2 and s.code.strip()]
    if len(usable) <= n:
        return usable
    step = len(usable) / n
    return [usable[int(i * step)] for i in range(n)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-file", type=int, default=4)
    ap.add_argument("--limit", type=int, default=400, help="max files")
    ap.add_argument("--show-failures", type=int, default=15)
    args = ap.parse_args()

    from services.ast_parser import ASTParser
    from services.preflight import run_preflight

    parser = ASTParser()
    counts = defaultdict(lambda: defaultdict(int))
    failures = defaultdict(list)
    files = skipped_files = 0
    t0 = time.time()

    for path in _files():
        if files >= args.limit:
            break
        rel = str(path.relative_to(ROOT))
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            smap = parser.parse(text, rel)
        except Exception:
            skipped_files += 1
            continue
        symbols = list(getattr(smap, "symbols", None) or [])
        # A name that appears more than once (nested helpers, overloads) is ambiguous: a real
        # edit names one symbol, so an ambiguous splice would measure the harness, not the gate.
        names = [s.full_path for s in symbols]
        top = [s for s in symbols if "." not in (s.full_path or "") and names.count(s.full_path) == 1]
        picks = _sample(top, args.per_file)
        if not picks:
            skipped_files += 1
            continue
        files += 1
        maps = {rel: (smap, None)}
        contents = {rel: text}
        cache: dict = {}
        ext = path.suffix
        for sym in picks:
            code = sym.code
            lines = code.splitlines()
            mid = next((ln for ln in lines[1:] if ln.strip() and len(ln.strip()) > 8), None)
            cases = {
                "valid_identity": (_edit(rel, sym.name, new_code=code), 0),
                "valid_comment": (_edit(rel, sym.name, new_code=code.rstrip("\n") + "\n" + COMMENT[ext] + "\n"), 0),
                "broken_syntax": (_edit(rel, sym.name, new_code=code.rstrip("\n") + "\n" + BAD_LINE[ext] + "\n"), 1),
            }
            if mid is not None:
                cases["valid_anchored"] = (_edit(rel, sym.name, old_code=mid, new_code=mid), 0)
            if ext == ".py" and lines and lines[0].lstrip().startswith("def "):
                indent = "    " + lines[0][: len(lines[0]) - len(lines[0].lstrip())]
                cases["broken_name"] = (
                    _edit(rel, sym.name, new_code=code.rstrip("\n") + f"\n{indent}zz_missing_name_91()\n"), 1)
            for name, (raw, want_min) in cases.items():
                try:
                    report = run_preflight([raw], [], maps, contents, cache)
                except Exception as exc:  # a crash is also a finding
                    counts[name]["error"] += 1
                    failures[name].append((rel, sym.name, f"EXC {exc!r}"[:160]))
                    continue
                n = len(report["problems"])
                skipped = bool(report["skipped"]) and n == 0
                if want_min == 0:
                    ok = n == 0
                else:
                    ok = n >= 1
                    if skipped:  # unspliceable block = not checked, track separately
                        counts[name]["not_checked"] += 1
                        continue
                counts[name]["ok" if ok else "bad"] += 1
                if not ok:
                    first = report["problems"][0] if report["problems"] else {}
                    failures[name].append((rel, sym.name, f"{first.get('check')}: {str(first.get('message'))[:110]}"))

    print(f"files={files} (unparseable/no-symbol skipped={skipped_files}) in {time.time()-t0:.0f}s")
    for name in ("valid_identity", "valid_anchored", "valid_comment", "broken_syntax", "broken_name"):
        c = counts.get(name)
        if not c:
            continue
        total = c["ok"] + c["bad"] + c["error"]
        kind = "false alarms" if name.startswith("valid") else "missed"
        print(f"{name:15s} n={total:5d}  ok={c['ok']:5d}  {kind}={c['bad']:4d}  errors={c['error']:3d}  not_checked={c['not_checked']}")
    for name, items in failures.items():
        if not items:
            continue
        print(f"\n-- {name}: first {min(len(items), args.show_failures)} of {len(items)}")
        for rel, sym, why in items[: args.show_failures]:
            print(f"   {rel} :: {sym} :: {why}")
    bad = sum(counts[n]["bad"] + counts[n]["error"] for n in ("valid_identity", "valid_anchored", "valid_comment"))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
