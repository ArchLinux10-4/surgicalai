#!/usr/bin/env python3
"""Generate AST and public-API manifests for the pipeline refactor gate.

Usage:
  cd backend && ../.venv/bin/python ../scripts/refactor/make_manifests.py [--base-sha SHA]
  cd backend && ../.venv/bin/python ../scripts/refactor/make_manifests.py --tools
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import inspect
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
DATA = BACKEND / "tests" / "data"


def _pipeline_text(base_sha: str | None) -> str:
    if base_sha:
        return subprocess.check_output(
            ["git", "show", f"{base_sha}:backend/services/pipeline.py"],
            cwd=ROOT,
            text=True,
        )
    path = BACKEND / "services" / "pipeline.py"
    if path.is_file():
        return path.read_text(encoding="utf-8")
    # Package form: concatenate modules in map order (excluding __init__)
    pkg = BACKEND / "services" / "pipeline"
    order = json.loads((ROOT / "scripts" / "refactor" / "module_map.json").read_text())["order"]
    return "\n".join((pkg / f"{m}.py").read_text(encoding="utf-8") for m in order)


def _node_names(node: ast.AST) -> list[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        out = []
        for t in node.targets:
            if isinstance(t, ast.Name):
                out.append(t.id)
        return out
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    if isinstance(node, (ast.Try, ast.If)):
        names = []
        for sub in ast.walk(node):
            if isinstance(sub, (ast.Import, ast.ImportFrom)):
                for a in sub.names:
                    names.append((a.asname or a.name).split(".")[0])
            elif isinstance(sub, ast.Assign):
                for t in sub.targets:
                    if isinstance(t, ast.Name):
                        names.append(t.id)
        return names
    return []


def _kind(node: ast.AST) -> str:
    return type(node).__name__


def make_ast_manifest(src: str) -> dict:
    tree = ast.parse(src)
    entries = []
    imports = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                imports.append({
                    "module": getattr(node, "module", None),
                    "name": a.name,
                    "asname": a.asname,
                    "level": getattr(node, "level", 0),
                })
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # module docstring
        if not isinstance(node, (
            ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
            ast.Assign, ast.AnnAssign, ast.Try, ast.If,
        )):
            continue
        dump = ast.dump(node, include_attributes=False)
        entries.append({
            "kind": _kind(node),
            "names": _node_names(node),
            "hash": hashlib.sha256(dump.encode()).hexdigest(),
            "lineno": getattr(node, "lineno", None),
        })
    return {
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "entries": entries,
        "imports": imports,
    }


def make_public_api() -> dict:
    sys.path.insert(0, str(BACKEND))
    import services.pipeline as pl  # noqa: WPS433
    out = {}
    for name in sorted(n for n in dir(pl) if not n.startswith("__")):
        obj = getattr(pl, name)
        entry = {"type": type(obj).__name__}
        if callable(obj) and not isinstance(obj, type):
            try:
                entry["signature"] = str(inspect.signature(obj))
            except (TypeError, ValueError):
                entry["signature"] = None
        out[name] = entry
    return out


def record_tool_names() -> dict:
    """Run only where services.pipeline is the untouched monolith (PR1 branch)."""
    code = (
        "import json, services.pipeline as p; "
        "print(json.dumps([t['name'] for t in p.AGENTIC_TOOLS_V2]))"
    )
    out = {}
    for key, flag in (("flag_off", "false"), ("flag_on", "true")):
        with tempfile.TemporaryDirectory() as state:
            env = {
                **os.environ,
                "PYTHONPATH": str(BACKEND),
                "SURGICALAI_STATE_DIR": state,
                "DATABASE_URL": "",
                "GITHUB_CONTEXT_TOOLS_ENABLED": flag,
            }
            res = subprocess.run(
                [sys.executable, "-c", code],
                cwd=BACKEND,
                env=env,
                capture_output=True,
                text=True,
                check=True,
                timeout=180,
            )
            out[key] = json.loads(res.stdout.strip().splitlines()[-1])
    if out["flag_on"] == out["flag_off"]:
        raise SystemExit(
            "flag_on == flag_off: GitHub context tools did not load. "
            "Silent import failure or flag ignored; report, do not record."
        )
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-sha", default=None)
    ap.add_argument(
        "--tools",
        action="store_true",
        help="Record AGENTIC_TOOLS_V2 name snapshots (flag off / flag on)",
    )
    args = ap.parse_args()
    DATA.mkdir(parents=True, exist_ok=True)
    src = _pipeline_text(args.base_sha)
    ast_m = make_ast_manifest(src)
    (DATA / "pipeline_ast_manifest.json").write_text(json.dumps(ast_m, indent=1) + "\n")
    print(
        f"wrote AST manifest: {len(ast_m['entries'])} entries, "
        f"{len(ast_m['imports'])} imports (python={ast_m['python']})"
    )
    # Public API requires importable current tree
    os.chdir(BACKEND)
    api = make_public_api()
    (DATA / "pipeline_public_api.json").write_text(json.dumps(api, indent=1) + "\n")
    print(f"wrote public API: {len(api)} names")
    if args.tools:
        tools = record_tool_names()
        (DATA / "agentic_tools_v2_names.json").write_text(
            json.dumps(tools, indent=1) + "\n"
        )
        print(
            f"wrote tool names: flag_off={len(tools['flag_off'])} "
            f"flag_on={len(tools['flag_on'])}"
        )


if __name__ == "__main__":
    main()
