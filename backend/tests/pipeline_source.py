"""One way for tests to read the pipeline code in any layout.

Layouts:
  monolith   services/pipeline.py
  mid-move   services/pipeline/__init__.py only (state right after `git mv`)
  split      leaf modules + generated __init__.py facade
"""
import ast
from pathlib import Path

_SERVICES = Path(__file__).resolve().parents[1] / "services"
_PKG = _SERVICES / "pipeline"

# Concatenation order follows first appearance of each module's names in the
# pre-split pipeline.py, so src.index(a) < src.index(b) checks stay meaningful.
# natural_pipeline must stay last: tests slice from "async def run_natural_pipeline_stream".
_ORDER = (
    "common", "file_manifest", "model_caps", "llm_calls", "plan_window", "prompts",
    "file_requests", "file_context", "qa", "snippet_apply", "tool_specs",
    "smart_pipeline", "chat_stream", "json_repair", "natural_pipeline",
)


def is_split() -> bool:
    """True once all leaf modules exist (generated package)."""
    present = [(_PKG / f"{m}.py").is_file() for m in _ORDER]
    if any(present) and not all(present):
        raise RuntimeError(
            "services/pipeline is partially generated; "
            "rerun scripts/refactor/split_pipeline.py"
        )
    return all(present)


def pipeline_files(*, include_init: bool = True) -> list[Path]:
    """Files holding the pipeline code. The facade is listed only in the split layout."""
    if is_split():
        files = [_PKG / f"{m}.py" for m in _ORDER]
        return files + [_PKG / "__init__.py"] if include_init else files
    if (_PKG / "__init__.py").is_file():  # mid-move: the whole monolith lives in __init__
        return [_PKG / "__init__.py"]
    return [_SERVICES / "pipeline.py"]


def pipeline_source() -> str:
    """Verbatim module bodies. Excludes the generated facade, which would inflate string counts."""
    return "\n".join(p.read_text(encoding="utf-8") for p in pipeline_files(include_init=False))


def pipeline_tree() -> ast.Module:
    return ast.parse(pipeline_source())
