"""Read-only, local TypeScript checks for proposed full-file replacements."""

import json
import os
from pathlib import Path
import shutil
import subprocess


_HELPER = Path(__file__).resolve().with_suffix(".cjs")
_APP_TS = _HELPER.parents[2] / "frontend/node_modules/typescript/lib/typescript.js"
_BUNDLED_TS = _HELPER.parents[1] / "vendor/typescript/lib/typescript.js"
_TIMEOUT = 60


def _runtime(root: Path) -> tuple[Path, Path]:
    electron = os.getenv("SURGICALAI_COMPILER_ELECTRON")
    if electron and _BUNDLED_TS.is_file():
        binary = Path(electron).resolve(strict=True)
        if not binary.is_relative_to(root) and not _BUNDLED_TS.resolve().is_relative_to(root):
            return binary, _BUNDLED_TS
    # Never search the workspace, including PATH entries like ./node_modules/.bin.
    search = os.pathsep.join(
        p for p in os.get_exec_path()
        if Path(p).is_absolute() and "node_modules" not in Path(p).parts
        and not Path(p).resolve().is_relative_to(root)
    )
    node = shutil.which("node", path=search)
    if not node or Path(node).resolve().is_relative_to(root):
        raise RuntimeError("Trusted Node.js runtime unavailable")
    compilers = [_APP_TS]
    tsc = shutil.which("tsc", path=search)
    if tsc:
        # npm's global tsc links to typescript/bin/tsc. Never execute the shim.
        binary = Path(tsc).resolve()
        if not binary.is_relative_to(root) and binary.parent.name == "bin":
            compilers.append(binary.parent.parent / "lib/typescript.js")
    for compiler in compilers:
        if compiler.is_file() and not compiler.resolve().is_relative_to(root):
            return Path(node).resolve(), compiler.resolve()
    raise RuntimeError("Trusted TypeScript compiler unavailable")


def check_project(root: str, candidates: dict[str, str], *,
                  originals: dict[str, str | None] | None = None) -> list[str]:
    """Return new project errors, or raise RuntimeError if coverage is uncertain.

    Keys are workspace-relative TypeScript paths; values are the proposed text.
    After saving, supply the same keys with their original text (None for a
    creation) so regressions already on disk are not mistaken for the baseline.
    """
    try:
        base = Path(root).resolve(strict=True)
        if not root or not base.is_dir() or not candidates:
            raise RuntimeError("Expected a local project and TypeScript candidates")
        if originals is not None and (originals.keys() != candidates.keys() or any(
                value is not None and not isinstance(value, str) for value in originals.values())):
            raise RuntimeError('Incomplete TypeScript Build baseline')
        for name, text in candidates.items():
            path = base / name
            if (not isinstance(text, str) or Path(name).is_absolute() or "\\" in name
                    or str(Path(name)) != name or ".." in Path(name).parts
                    or path.resolve() != path or (path.exists() and not path.is_file())
                    or path.suffix not in {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"}):
                raise RuntimeError(f"Unsupported TypeScript candidate: {name}")
        node, compiler = _runtime(base)
        env = {"PATH": os.defpath}
        if compiler == _BUNDLED_TS:
            env["ELECTRON_RUN_AS_NODE"] = "1"
        result = subprocess.run(
            [str(node), str(_HELPER), str(compiler)],
            input=json.dumps({"root": str(base), "candidates": candidates, "originals": originals}),
            encoding="utf-8", capture_output=True, timeout=_TIMEOUT,
            cwd=_HELPER.parent, env=env,
        )
        if result.returncode:
            raise RuntimeError(f"TypeScript check incomplete: {result.stderr.strip()[:1500]}")
        errors = json.loads(result.stdout)["diagnostics"]
        if not isinstance(errors, list) or not all(isinstance(e, str) and e for e in errors):
            raise RuntimeError("Invalid TypeScript check result")
        return errors
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("TypeScript check timed out") from exc
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise RuntimeError(f"TypeScript check unavailable: {exc}") from exc
