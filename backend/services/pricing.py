"""Load model_prices.json and compute list-price cost in nano-USD."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path
from typing import Any

_NANO_PER_USD = Decimal("1000000000")
_ONE_M = Decimal("1000000")
_PRICES_PATH = Path(__file__).resolve().parent.parent / "data" / "model_prices.json"
_cache_mtime: float = 0.0
_cache_data: dict | None = None


@dataclass(frozen=True)
class UsageTokens:
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    web_search_calls: int = 0
    prompt_tokens_for_tier: int | None = None  # total prompt side for tier pick


@dataclass(frozen=True)
class ModelPrice:
    model_id: str
    provider: str
    rates: dict[str, str]
    unpriced: bool
    unverified: bool


@dataclass(frozen=True)
class CostResult:
    cost_nano_usd: int | None
    rates: dict
    price_version: str
    unpriced: bool


def _quantize_nano(tokens: int, rate_per_m: Decimal) -> int:
    if tokens <= 0 or rate_per_m <= 0:
        return 0
    usd = (Decimal(tokens) / _ONE_M) * rate_per_m
    nano = (usd * _NANO_PER_USD).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(nano)


def load_prices() -> dict:
    global _cache_mtime, _cache_data
    try:
        mtime = os.path.getmtime(_PRICES_PATH)
    except OSError:
        return {"version": "missing", "models": {}, "prefix_rules": [], "free_prefixes": []}
    if _cache_data is not None and mtime == _cache_mtime:
        return _cache_data
    with open(_PRICES_PATH, encoding="utf-8") as f:
        _cache_data = json.load(f)
    _cache_mtime = mtime
    return _cache_data


def price_version() -> str:
    return str(load_prices().get("version") or "unknown")


def _parse_rate(val: Any) -> Decimal:
    if val is None:
        return Decimal("0")
    return Decimal(str(val))


_DATE_SUFFIX = re.compile(r"-(\d{4}-\d{2}-\d{2}|\d{8})$")


def resolve(model: str) -> ModelPrice | None:
    """exact -> alias -> free prefix -> dated snapshot (``-2025-04-14`` / ``-20260101``) -> prefix rules."""
    if not model:
        return None
    found = _resolve_once(model)
    if found is None:
        base = _DATE_SUFFIX.sub("", model)
        if base != model:
            found = _resolve_once(base)
    return found


def _resolve_once(model: str) -> ModelPrice | None:
    data = load_prices()
    models = data.get("models") or {}
    free_prefixes = data.get("free_prefixes") or []
    for p in free_prefixes:
        if model.startswith(p):
            return ModelPrice(
                model_id=model,
                provider="ollama",
                rates={"input": "0", "output": "0", "cache_read": "0", "cache_write_5m": "0"},
                unpriced=False,
                unverified=False,
            )
    if model in models:
        raw = models[model]
        return _raw_to_price(model, raw)
    # alias scan
    for mid, raw in models.items():
        aliases = raw.get("aliases") or []
        if model in aliases:
            return _raw_to_price(mid, raw)
    # prefix rules longest first
    rules = sorted(data.get("prefix_rules") or [], key=lambda r: len(r.get("prefix") or ""), reverse=True)
    for rule in rules:
        prefix = rule.get("prefix") or ""
        use = rule.get("use") or ""
        if prefix and model.startswith(prefix) and use in models:
            return _raw_to_price(use, models[use])
    return None


def _raw_to_price(model_id: str, raw: dict) -> ModelPrice:
    unverified = bool(raw.get("unverified"))
    unpriced = unverified or not raw.get("input")
    rates = {
        "input": str(raw.get("input", "0")),
        "output": str(raw.get("output", "0")),
        "cache_read": str(raw.get("cache_read", raw.get("input", "0"))),
        "cache_write_5m": str(raw.get("cache_write_5m", raw.get("input", "0"))),
    }
    if raw.get("per_call"):
        rates["per_call"] = raw["per_call"]
    if raw.get("tiers"):
        rates["tiers"] = raw["tiers"]
    return ModelPrice(
        model_id=model_id,
        provider=str(raw.get("provider") or ""),
        rates=rates,
        unpriced=unpriced,
        unverified=unverified,
    )


def _pick_tier_rates(price: ModelPrice, usage: UsageTokens) -> dict[str, Decimal]:
    tiers = price.rates.get("tiers")
    if not tiers or not isinstance(tiers, list):
        return {k: _parse_rate(v) for k, v in price.rates.items() if k in ("input", "output", "cache_read", "cache_write_5m")}
    prompt = usage.prompt_tokens_for_tier
    if prompt is None:
        prompt = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
    chosen = tiers[-1]  # above every threshold means the highest tier, never the cheapest
    for tier in tiers:
        threshold = int(tier.get("prompt_tokens_max") or 0)
        if prompt <= threshold:
            chosen = tier
            break
    return {
        "input": _parse_rate(chosen.get("input", price.rates.get("input"))),
        "output": _parse_rate(chosen.get("output", price.rates.get("output"))),
        "cache_read": _parse_rate(chosen.get("cache_read", price.rates.get("cache_read"))),
        "cache_write_5m": _parse_rate(chosen.get("cache_write_5m", price.rates.get("cache_write_5m"))),
    }


def compute_cost(model: str, usage: UsageTokens) -> CostResult:
    ver = price_version()
    price = resolve(model)
    if price is None or price.unpriced:
        return CostResult(cost_nano_usd=None, rates={}, price_version=ver, unpriced=True)
    tier_rates = _pick_tier_rates(price, usage)
    total = (
        _quantize_nano(usage.input_tokens, tier_rates["input"])
        + _quantize_nano(usage.cache_read_tokens, tier_rates["cache_read"])
        + _quantize_nano(usage.cache_write_tokens, tier_rates["cache_write_5m"])
        + _quantize_nano(usage.output_tokens, tier_rates["output"])
    )
    per_call = price.rates.get("per_call") or {}
    if isinstance(per_call, dict) and usage.web_search_calls:
        ws = _parse_rate(per_call.get("web_search", "0"))
        total += int((ws * Decimal(usage.web_search_calls) * _NANO_PER_USD).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return CostResult(
        cost_nano_usd=total,
        rates={**price.rates, **{k: str(v) for k, v in tier_rates.items()}},
        price_version=ver,
        unpriced=False,
    )


def nano_to_usd_str(nano: int | None) -> str:
    if nano is None:
        return ""
    d = (Decimal(nano) / _NANO_PER_USD).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    return format(d, "f")


def catalog_model_ids_missing_price(catalog_ids: list[str]) -> list[str]:
    """Return catalog ids that resolve to None or unpriced."""
    missing = []
    for mid in catalog_ids:
        p = resolve(mid)
        if p is None or p.unpriced:
            missing.append(mid)
    return missing