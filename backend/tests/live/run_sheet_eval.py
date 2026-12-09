"""Optional live sheet eval — run with SHEET_LIVE_EVAL=1 and provider keys."""
from __future__ import annotations

import os
import sys


def main() -> int:
    if os.getenv("SHEET_LIVE_EVAL") != "1":
        print("Skipped: set SHEET_LIVE_EVAL=1", file=sys.stderr)
        return 0
    providers = "claude,gpt,grok,gemini"
    if "--providers" in sys.argv:
        i = sys.argv.index("--providers")
        if i + 1 < len(sys.argv):
            providers = sys.argv[i + 1]
    print(
        "Live sheet eval: set provider API keys, then drive the real pipeline "
        f"in Edit/Agent against sheet_fixtures. Providers={providers}. "
        "Save per-provider reports under backend/tests/live/reports/."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())