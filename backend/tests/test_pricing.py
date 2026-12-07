import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services.pricing import UsageTokens, compute_cost, resolve, load_prices


def test_resolve_prefix_claude_snapshot():
    p = resolve("claude-sonnet-5-20260101")
    assert p is not None
    assert not p.unpriced


def test_ollama_free():
    p = resolve("ollama:qwen2.5-coder:7b")
    assert p is not None and not p.unpriced
    c = compute_cost("ollama:qwen2.5-coder:7b", UsageTokens(input_tokens=1000, output_tokens=500))
    assert c.cost_nano_usd == 0


def test_small_call_nano_rounding():
    c = compute_cost("gpt-6-luna", UsageTokens(input_tokens=5, output_tokens=0))
    assert c.cost_nano_usd is not None
    assert c.cost_nano_usd >= 1


def test_unverified_unpriced():
    # gpt-image entries may be unverified — compute returns unpriced
    raw = (load_prices().get("models") or {}).get("gpt-image-2")
    if raw and raw.get("unverified"):
        c = compute_cost("gpt-image-2", UsageTokens(output_tokens=1))
        assert c.unpriced