"""Optional live sheet eval — run with SHEET_LIVE_EVAL=1 and provider keys."""
from __future__ import annotations

import os
import sys


def main() -> int:
    if os.getenv("SHEET_LIVE_EVAL") != "1":
        print("Skipped: set SHEET_LIVE_EVAL=1", file=sys.stderr)
        return 0
    print("Live sheet eval harness placeholder — attach provider probes manually.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())