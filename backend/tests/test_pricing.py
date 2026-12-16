"""Pricing math and lookup. Uses a temp price file for exact arithmetic, plus spot checks on the real table."""
import json
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services import pricing
from services.pricing import UsageTokens, compute_cost, load_prices, nano_to_usd_str, resolve


@pytest.fixture()
def table(monkeypatch, tmp_path):
    """Install a small price file; returns a writer so tests can swap its contents."""
    path = tmp_path / "prices.json"

    def write(models, **extra):
        path.write_text(json.dumps({"version": "t.1", "models": models, "prefix_rules": [],
                                    "free_prefixes": ["ollama:"], **extra}))
        monkeypatch.setattr(pricing, "_cache_data", None)

    monkeypatch.setattr(pricing, "_PRICES_PATH", path)
    return write


# --- lookup -----------------------------------------------------------------

def test_exact_alias_dated_snapshot_and_free(table):
    table({"m": {"provider": "openai", "input": "1", "output": "2", "aliases": ["m-latest"]}})
    assert resolve("m").model_id == "m"
    assert resolve("m-latest").model_id == "m"
    assert resolve("m-2025-04-14").model_id == "m"
    assert resolve("m-20260101").model_id == "m"
    assert resolve("ollama:qwen2.5-coder:7b").rates["input"] == "0"
    assert resolve("nope") is None and resolve("") is None


def test_dated_snapshot_prefers_the_more_specific_model(table):
    table({"gpt-x": {"provider": "openai", "input": "1", "output": "1"},
           "gpt-x-mini": {"provider": "openai", "input": "9", "output": "9"}})
    assert resolve("gpt-x-mini-2025-01-01").model_id == "gpt-x-mini"


def test_prefix_rule_longest_wins(table):
    table({"a": {"provider": "x", "input": "1", "output": "1"}, "b": {"provider": "x", "input": "2", "output": "2"}},
          prefix_rules=[{"prefix": "fam-", "use": "a"}, {"prefix": "fam-big-", "use": "b"}])
    assert resolve("fam-big-1").model_id == "b" and resolve("fam-small").model_id == "a"


# --- arithmetic -------------------------------------------------------------

def test_small_call_is_not_rounded_to_zero(table):
    table({"cheap": {"provider": "openai", "input": "0.10", "output": "0.50"}})
    assert compute_cost("cheap", UsageTokens(input_tokens=5)).cost_nano_usd == 500  # 5 tok at $0.10/M
    assert compute_cost("cheap", UsageTokens(output_tokens=1)).cost_nano_usd == 500


def test_all_buckets_add_up_exactly(table):
    table({"m": {"provider": "anthropic", "input": "2", "output": "10", "cache_read": "0.2", "cache_write_5m": "2.5"}})
    c = compute_cost("m", UsageTokens(input_tokens=1_000_000, cache_read_tokens=1_000_000,
                                      cache_write_tokens=1_000_000, output_tokens=1_000_000))
    assert c.cost_nano_usd == (2 + 0.2 + 2.5 + 10) * 1_000_000_000
    assert nano_to_usd_str(c.cost_nano_usd) == "14.7000"


def test_cache_rates_default_to_input_rate_when_missing(table):
    table({"m": {"provider": "openai", "input": "2", "output": "8"}})
    assert compute_cost("m", UsageTokens(cache_read_tokens=1_000_000)).cost_nano_usd == 2_000_000_000


def test_web_search_per_call_fee(table):
    table({"m": {"provider": "anthropic", "input": "1", "output": "1", "per_call": {"web_search": "0.01"}}})
    assert compute_cost("m", UsageTokens(web_search_calls=3)).cost_nano_usd == 30_000_000  # 3 x $0.01


def test_tiers_pick_by_total_prompt_and_use_highest_when_above_all(table):
    tiers = [{"prompt_tokens_max": 100, "input": "1", "output": "1"},
             {"prompt_tokens_max": 1000, "input": "2", "output": "2"}]
    table({"m": {"provider": "x", "input": "1", "output": "1", "tiers": tiers}})
    one_m = 1_000_000
    assert compute_cost("m", UsageTokens(input_tokens=50)).rates["input"] == "1"
    assert compute_cost("m", UsageTokens(input_tokens=500)).rates["input"] == "2"
    # cached and written tokens count toward the prompt side
    assert compute_cost("m", UsageTokens(input_tokens=50, cache_read_tokens=500)).rates["input"] == "2"
    # beyond every threshold: the most expensive tier, never silently the cheapest
    assert compute_cost("m", UsageTokens(input_tokens=5000)).rates["input"] == "2"
    assert compute_cost("m", UsageTokens(input_tokens=one_m)).cost_nano_usd == 2_000_000_000


def test_unverified_and_unknown_models_are_unpriced_never_guessed(table):
    table({"u": {"provider": "openai", "unverified": True}})
    for model in ("u", "never-heard-of-it"):
        c = compute_cost(model, UsageTokens(input_tokens=10, output_tokens=10))
        assert c.unpriced and c.cost_nano_usd is None


def test_ollama_is_free_not_unpriced(table):
    table({})
    c = compute_cost("ollama:x", UsageTokens(input_tokens=1000, output_tokens=500))
    assert c.cost_nano_usd == 0 and not c.unpriced


def test_price_file_reload_on_mtime_change(table, tmp_path):
    table({"m": {"provider": "x", "input": "1", "output": "1"}})
    assert compute_cost("m", UsageTokens(input_tokens=1_000_000)).cost_nano_usd == 1_000_000_000
    path = pricing._PRICES_PATH
    path.write_text(json.dumps({"version": "t.2", "models": {"m": {"provider": "x", "input": "3", "output": "3"}},
                                "prefix_rules": [], "free_prefixes": []}))
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 5))
    assert compute_cost("m", UsageTokens(input_tokens=1_000_000)).cost_nano_usd == 3_000_000_000
    assert pricing.price_version() == "t.2"


# --- the real table (values transcribed from the vendor pricing pages) ----------

REAL = {
    # model: (input, output, cache_read) per 1M tokens, from the vendor pages on 2026-12-07
    "claude-fable-5-2": ("8", "40", "0.20"),
    "claude-opus-5-5": ("4", "20", "0.20"),
    "claude-opus-5": ("5", "25", "0.50"),
    "claude-opus-4-5": ("5", "25", "0.50"),
    "claude-sonnet-5-5": ("2", "10", "0.10"),
    "claude-sonnet-5": ("2", "10", "0.20"),
    "claude-haiku-4-5": ("1", "5", "0.10"),
    "gpt-6.3-astra": ("8", "40", "0.40"),
    "gpt-6.2-astra": ("8", "40", "0.40"),
    "gpt-6.1-terra": ("1", "5", "0.05"),
    "gpt-5.6-sol": ("5", "30", "0.50"),
    "gpt-5.5": ("5", "30", "0.50"),
    "gpt-4.1": ("2", "8", "0.50"),
    "grok-4.7": ("2", "6", "0.50"),
    "grok-4.5": ("2", "6", "0.30"),
}


@pytest.mark.parametrize("model,rates", REAL.items())
def test_real_table_matches_vendor_pages(model, rates):
    p = resolve(model)
    assert p is not None and not p.unpriced
    assert (p.rates["input"], p.rates["output"], p.rates["cache_read"]) == rates


def test_real_table_long_context_tiers():
    # Haiku 5.5: prompts over 100k tokens cost 5x
    low = compute_cost("claude-haiku-5-5", UsageTokens(input_tokens=1_000_000, prompt_tokens_for_tier=100_000))
    high = compute_cost("claude-haiku-5-5", UsageTokens(input_tokens=1_000_000, prompt_tokens_for_tier=100_001))
    assert (low.cost_nano_usd, high.cost_nano_usd) == (100_000_000, 500_000_000)
    # xAI >= 200k prompt tokens doubles input and output
    assert compute_cost("grok-4.7", UsageTokens(input_tokens=199_999)).rates["input"] == "2"
    assert compute_cost("grok-4.7", UsageTokens(input_tokens=200_000)).rates["input"] == "4"
    # OpenAI long context is > 272K
    assert compute_cost("gpt-6.2-sol", UsageTokens(input_tokens=272_000)).rates["output"] == "10"
    assert compute_cost("gpt-6.2-sol", UsageTokens(input_tokens=272_001)).rates["output"] == "15"
    # GPT-6.3 Astra (developers.openai.com/api/docs/pricing, Standard): short $8/$40/$0.40,
    # above 272K input the whole request is $16/$60/$0.80.
    short = compute_cost("gpt-6.3-astra", UsageTokens(input_tokens=272_000)).rates
    long_ = compute_cost("gpt-6.3-astra", UsageTokens(input_tokens=272_001)).rates
    assert (short["input"], short["output"], short["cache_read"]) == ("8", "40", "0.40")
    assert (long_["input"], long_["output"], long_["cache_read"]) == ("16", "60", "0.80")


def test_every_priced_entry_cites_a_source_and_date():
    for mid, raw in (load_prices().get("models") or {}).items():
        if raw.get("unverified"):
            continue
        assert raw.get("source_url", "").startswith("https://"), mid
        assert raw.get("verified_on"), mid


def test_real_dated_snapshot_resolves():
    assert resolve("gpt-4.1-2025-04-14").model_id == "gpt-4.1"
    assert resolve("claude-sonnet-5-20260101").model_id == "claude-sonnet-5"
    assert resolve("claude-opus-5-5-20260101").model_id == "claude-opus-5-5"
