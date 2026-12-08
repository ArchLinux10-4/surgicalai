#!/usr/bin/env python3
"""Split backend/services/pipeline.py into a services/pipeline/ package.

Deterministic regenerator. Do not hand-edit generated modules — fix the map
or this script and re-run.

Usage (from repo root):
  python3 scripts/refactor/split_pipeline.py --base-sha HEAD --out backend/services/pipeline
"""
from __future__ import annotations

import argparse
import ast
import builtins
import collections
import json
import subprocess
import symtable
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAP_PATH = ROOT / "scripts" / "refactor" / "module_map.json"

SHIM = '''
import sys as _sys
import types as _types

_MISSING = object()
_SUBMODULES = tuple(
    _sys.modules[f"{__name__}.{m}"]
    for m in ({order_tuple})
)


class _PipelineModule(_types.ModuleType):
    """Make monkeypatch.setattr(pipeline, name, value) reach code that moved to submodules.

    A function that moved keeps its own module globals, so a patch on the facade would be
    invisible to it. Forward the new value to every submodule whose global of that name is the
    same object as the facade's current one. Undo works because it also goes through setattr.
    """

    def __setattr__(self, name, value):
        old = self.__dict__.get(name, _MISSING)
        super().__setattr__(name, value)
        if old is _MISSING or name.startswith("__"):
            return
        for sub in _SUBMODULES:
            if sub.__dict__.get(name, _MISSING) is old:
                sub.__dict__[name] = value


_sys.modules[__name__].__class__ = _PipelineModule
'''


def load_src(base_sha: str | None, src_path: Path) -> str:
    if base_sha:
        return subprocess.check_output(
            ["git", "show", f"{base_sha}:backend/services/pipeline.py"],
            cwd=ROOT,
            text=True,
        )
    return src_path.read_text(encoding="utf-8")


def seg_start(node: ast.AST) -> int:
    s = node.lineno
    decos = getattr(node, "decorator_list", None) or []
    if decos:
        s = min([s] + [d.lineno for d in decos])
    return s


def classify(tree: ast.Module, name_to_mod: dict[str, str]):
    imports: dict[str, tuple] = {}
    defs: list[tuple[list[str], ast.AST, str]] = []
    lines = None  # filled by caller via closure if needed

    def bind_try_if(node: ast.AST) -> list[str]:
        bound = []
        for sub in ast.walk(node):
            if isinstance(sub, (ast.Import, ast.ImportFrom)):
                for a in sub.names:
                    bound.append((a.asname or a.name).split(".")[0])
            elif isinstance(sub, ast.Assign):
                for t in sub.targets:
                    if isinstance(t, ast.Name):
                        bound.append(t.id)
        return bound

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                nm = (a.asname or a.name).split(".")[0]
                if isinstance(node, ast.ImportFrom):
                    imports[nm] = ("from", node.module, a.name, a.asname, node.level)
                else:
                    imports[nm] = ("imp", a.name, a.asname)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            mod = name_to_mod.get(node.name)
            if mod is None:
                raise SystemExit(f"unmapped definition: {node.name} at L{node.lineno}")
            defs.append(([node.name], node, mod))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            if not names:
                continue
            mod = name_to_mod.get(names[0])
            if mod is None:
                raise SystemExit(f"unmapped assign: {names} at L{node.lineno}")
            for n in names:
                if name_to_mod.get(n) not in (None, mod):
                    raise SystemExit(f"name {n} mapped to multiple modules")
                name_to_mod.setdefault(n, mod)
            defs.append((names, node, mod))
        elif isinstance(node, (ast.Try, ast.If)):
            bound = bind_try_if(node)
            mod = None
            for b in bound:
                if b in name_to_mod:
                    mod = name_to_mod[b]
                    break
            if mod is None and bound:
                # Try/If that only binds imports listed in the map
                for b in bound:
                    if b in name_to_mod:
                        mod = name_to_mod[b]
                        break
            if mod is None:
                # Heuristic: AsyncAnthropic / HAS_* belong to common; AGENTIC to tool_specs
                joined = " ".join(bound)
                if any(x in joined for x in ("AsyncAnthropic", "HAS_ANTHROPIC", "HAS_GOOGLE", "_google_")):
                    mod = "common"
                elif any(x in joined for x in ("AGENTIC", "_ARCH_SEARCH", "_GH_CTX", "_github_context", "_P12", "_P13")):
                    mod = "tool_specs"
                else:
                    raise SystemExit(f"unmapped Try/If at L{node.lineno} binds {bound}")
            for b in bound:
                name_to_mod.setdefault(b, mod)
                imports.pop(b, None)
            defs.append((bound, node, mod))
        elif isinstance(node, ast.Expr):
            continue
        else:
            raise SystemExit(f"unsupported top-level node {type(node).__name__} at L{getattr(node,'lineno', '?')}")

    # Validate every mapped name appears
    defined = set()
    for names, _, _ in defs:
        defined.update(names)
    missing = sorted(set(name_to_mod) - defined)
    # Some map names are only bound inside Try (already in defined) or are aliases
    # Filter names that are in the JSON map but may be import aliases rebound
    really_missing = [n for n in missing if n not in imports]
    if really_missing:
        # Soft: warn but continue for names that are only expected as side-bindings
        print("WARNING: mapped names not found as defs:", really_missing[:20])

    return imports, defs, name_to_mod


def segment_text(src_lines: list[str], nodes: list[ast.AST], node: ast.AST) -> str:
    prev_end = 0
    for n in nodes:
        if n is node:
            break
        prev_end = n.end_lineno
    start = seg_start(node)
    chunk = src_lines[prev_end:start - 1]
    keep = []
    for ln in reversed(chunk):
        if ln.strip() == "" or ln.lstrip().startswith("#"):
            keep.append(ln)
        else:
            break
    lead = list(reversed(keep))
    while lead and lead[0].strip() == "":
        lead.pop(0)
    body = src_lines[start - 1:node.end_lineno]
    return "\n".join(lead + body)


def collect_refs(node: ast.AST, names: list[str], top_tables: dict) -> set[str]:
    acc: set[str] = set()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in top_tables:
        def walk_sym(tab):
            for s in tab.get_symbols():
                if s.is_referenced() and (s.is_global() or tab.get_type() == "module"):
                    acc.add(s.get_name())
            for c in tab.get_children():
                walk_sym(c)
        walk_sym(top_tables[node.name])
        parts = []
        if hasattr(node, "args"):
            parts += [node.args, node.returns]
        parts += list(node.decorator_list) + list(getattr(node, "bases", [])) + list(getattr(node, "keywords", []))
        for p in parts:
            if p is None:
                continue
            for x in ast.walk(p):
                if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load):
                    acc.add(x.id)
    else:
        for x in ast.walk(node):
            if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load):
                acc.add(x.id)
    return acc - set(names)


def imp_line(info: tuple) -> str:
    if info[0] == "from":
        _, mod, orig, asn, level = info
        dots = "." * (level or 0)
        target = f"{orig} as {asn}" if asn else orig
        return f"from {dots}{mod or ''} import {target}"
    _, name, asn = info
    return f"import {name} as {asn}" if asn else f"import {name}"


def write_module(path: Path, mod: str, segs: list[str], cross: dict[str, set], needed_imp: set, imports: dict):
    lines = [
        f'"""services.pipeline.{mod}: moved verbatim from services/pipeline.py '
        f'(see scripts/refactor/split_pipeline.py)."""',
        "",
    ]
    # stdlib / third-party imports
    plain = []
    by_from: dict[str, list[str]] = collections.defaultdict(list)
    for nm in sorted(needed_imp):
        info = imports[nm]
        if info[0] == "imp":
            plain.append(imp_line(info))
        else:
            _, modname, orig, asn, level = info
            target = f"{orig} as {asn}" if asn else orig
            key = ("." * (level or 0)) + (modname or "")
            by_from[key].append(target)
    lines.extend(plain)
    for modname in sorted(by_from):
        items = sorted(set(by_from[modname]))
        if len(items) == 1:
            lines.append(f"from {modname} import {items[0]}")
        else:
            lines.append(f"from {modname} import (")
            for it in items:
                lines.append(f"    {it},")
            lines.append(")")
    for other in sorted(cross):
        items = sorted(cross[other])
        if not items:
            continue
        lines.append(f"from .{other} import (")
        for it in items:
            lines.append(f"    {it},")
        lines.append(")")
    lines.append("")
    lines.append("")
    body = "\n\n\n".join(segs)
    path.write_text("\n".join(lines) + body + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-sha", default=None)
    ap.add_argument("--out", default=str(ROOT / "backend" / "services" / "pipeline"))
    ap.add_argument("--src", default=str(ROOT / "backend" / "services" / "pipeline.py"))
    args = ap.parse_args()

    mcfg = json.loads(MAP_PATH.read_text())
    order = mcfg["order"]
    name_to_mod: dict[str, str] = {}
    for mod, names in mcfg["names"].items():
        for n in names:
            if n in name_to_mod and name_to_mod[n] != mod:
                raise SystemExit(f"duplicate map entry for {n}: {name_to_mod[n]} vs {mod}")
            name_to_mod[n] = mod

    src = load_src(args.base_sha, Path(args.src))
    src_lines = src.splitlines()
    tree = ast.parse(src)
    imports, defs, name_to_mod = classify(tree, name_to_mod)

    st = symtable.symtable(src, "pipeline.py", "exec")
    top_tables = {c.get_name(): c for c in st.get_children()}

    # Preserve original node order for segments
    nodes_in_order = [n for _, n, _ in defs]
    # Also include top-level import nodes for facade rewrite — handled separately

    mods: dict[str, dict] = {m: {"segs": [], "cross": collections.defaultdict(set), "imp": set(), "names": []} for m in order}

    for names, node, mod in defs:
        text = segment_text(src_lines, [n for n in tree.body if not isinstance(n, ast.Expr) or not isinstance(getattr(n, "value", None), ast.Constant)], node)
        # Better prev_end: among all tree.body nodes
        text = segment_text_ordered(src_lines, tree.body, node)
        mods[mod]["segs"].append((node.lineno, text))
        mods[mod]["names"].extend(names)
        for g in collect_refs(node, names, top_tables):
            if g in name_to_mod and name_to_mod[g] != mod:
                mods[mod]["cross"][name_to_mod[g]].add(g)
            elif g in imports:
                mods[mod]["imp"].add(g)
            elif g in dir(builtins):
                continue
            elif g in set(names):
                continue
            # else: local / undefined — pyflakes will catch

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    # Validate layering
    allowed = {k: set(v) for k, v in mcfg["allowed_imports"].items()}
    for mod, M in mods.items():
        bad = set(M["cross"]) - allowed.get(mod, set())
        if bad:
            raise SystemExit(f"layering violation in {mod}: imports {sorted(bad)}")

    for mod in order:
        M = mods[mod]
        segs = [t for _, t in sorted(M["segs"], key=lambda x: x[0])]
        write_module(out / f"{mod}.py", mod, segs, M["cross"], M["imp"], imports)
        print(f"  {mod}: {len(M['names'])} names, {sum(len(t.splitlines()) for t in segs)} lines, "
              f"cross={sorted(M['cross'])}, imp={len(M['imp'])}")

    # Facade __init__.py
    init_lines = [
        '"""Two-model AI pipeline facade. Implementation lives in submodules; this module re-exports every name '
        'the old single-file services/pipeline.py exposed."""',
        "",
    ]
    # Re-emit every original top-level import exactly (from tree.body Import/ImportFrom, not Try)
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            # Use original source segment
            start = node.lineno
            end = node.end_lineno
            init_lines.append("\n".join(src_lines[start - 1:end]))
    init_lines.append("")
    for mod in order:
        names = sorted(set(mods[mod]["names"]))
        init_lines.append(f"from .{mod} import (  # noqa: F401")
        for n in names:
            init_lines.append(f"    {n},")
        init_lines.append(")")
        init_lines.append("")
    order_tuple = ", ".join(repr(m) for m in order)
    init_lines.append(SHIM.replace("{order_tuple}", order_tuple).lstrip("\n"))
    (out / "__init__.py").write_text("\n".join(init_lines) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(order)} modules + __init__)")


def segment_text_ordered(src_lines: list[str], body: list[ast.AST], node: ast.AST) -> str:
    prev_end = 0
    for n in body:
        if n is node:
            break
        prev_end = getattr(n, "end_lineno", prev_end) or prev_end
    start = seg_start(node)
    chunk = src_lines[prev_end:start - 1]
    keep = []
    for ln in reversed(chunk):
        if ln.strip() == "" or ln.lstrip().startswith("#"):
            keep.append(ln)
        else:
            break
    lead = list(reversed(keep))
    while lead and lead[0].strip() == "":
        lead.pop(0)
    body_lines = src_lines[start - 1:node.end_lineno]
    return "\n".join(lead + body_lines)


if __name__ == "__main__":
    main()
