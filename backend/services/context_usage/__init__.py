"""Context usage meter — provider-accurate prompt sizing for the composer UI.

New package (outside services.pipeline). Lazy-imports pipeline helpers so the
layering DAG stays intact. Callers import from here or from leaf modules.
"""

from .report import build_context_usage_report

__all__ = ["build_context_usage_report"]
