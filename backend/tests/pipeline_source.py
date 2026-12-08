"""One way for tests to read the pipeline code, whether it is one file or a package."""
import ast
from pathlib import Path

_SERVICES = Path(__file__).resolve().parents[1] / "services"
# Concatenation order follows first appearance of each module's names in the
# pre-split pipeline.py so src.index() order checks stay meaningful. natural
# must stay last: several tests scope with src[src.index("async def run_natural..."):].
_ORDER = (
    "common",
    "file_manifest",
    "model_caps",
    "llm_calls",
    "plan_window",
    "prompts",
    "file_requests",
    "file_context",
    "qa",
    "snippet_apply",
    "tool_specs",
    "smart_pipeline",
    "chat_stream",
    "json_repair",
    "natural_pipeline",
)


def pipeline_files(*, include_init: bool = True) -> list[Path]:
    """Paths for pyflakes / package-wide checks. Includes the facade by default."""
    pkg = _SERVICES / "pipeline"
    if pkg.is_dir():
        files = [pkg / f"{m}.py" for m in _ORDER]
        if include_init:
            files.append(pkg / "__init__.py")
        return files
    return [_SERVICES / "pipeline.py"]


def pipeline_source() -> str:
    """Concatenated verbatim module bodies (excludes generated ``__init__.py``).

    Source-reading tests assert on the moved implementation. The facade is new
    generated glue (re-exports + patch shim) and would inflate string counts.
    """
    return "\n".join(
        p.read_text(encoding="utf-8") for p in pipeline_files(include_init=False)
    )


def pipeline_tree() -> ast.Module:
    return ast.parse(pipeline_source())
