"""pyflakes F821/F823 on the live pipeline.

Plan builds used to crash because MAX_QA_RETRIES was read before its only
assignment. pyflakes reports that as "undefined name" / "referenced before
assignment". Unused imports are pre-existing and are not this gate.
"""
from __future__ import annotations

import io
import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from pipeline_source import pipeline_files  # noqa: E402


def test_pipeline_has_no_unbound_names():
    from pyflakes.api import checkPath
    from pyflakes.reporter import Reporter

    out = io.StringIO()
    reporter = Reporter(out, out)
    for path in pipeline_files():
        checkPath(str(path), reporter)
    bad = [
        line for line in out.getvalue().splitlines()
        if "undefined name" in line or "referenced before assignment" in line
    ]
    assert bad == [], "\n".join(bad)
