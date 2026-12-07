#!/usr/bin/env python3
"""Exit non-zero when catalog models lack priced entries."""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from tests.test_pricing_coverage import _all_required_ids, KNOWN_UNPRICED_LEGACY
from services.pricing import resolve


def main() -> int:
    missing = []
    for mid in _all_required_ids():
        if mid in KNOWN_UNPRICED_LEGACY:
            continue
        p = resolve(mid)
        if p is None or p.unpriced:
            missing.append(mid)
    if missing:
        print("WARN: model_prices.json missing priced entries for:", ", ".join(missing[:40]))
        if len(missing) > 40:
            print(f"  ... and {len(missing) - 40} more")
        return 1
    print("OK: all catalog models have prices")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())