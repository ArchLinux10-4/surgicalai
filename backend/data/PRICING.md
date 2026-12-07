# Model pricing runbook

Prices live in `model_prices.json` (USD per 1M tokens, strings so they parse exactly). Every priced entry
must carry `source_url` and `verified_on`; `tests/test_pricing.py` enforces that.

## Where the numbers come from

Copy them from the vendor pages, never from memory or from the catalog descriptions:

| Provider | Page |
|----------|------|
| Anthropic | https://docs.anthropic.com/en/docs/about-claude/pricing |
| OpenAI | https://platform.openai.com/docs/pricing (Standard tab, not Batch/Flex/Fast) |
| xAI | https://docs.x.ai/docs/models |

If a model is not on the page, add it as `{"provider": "...", "unverified": true}`. Its rows then show as
"not priced" instead of a made-up number, and you list it in `KNOWN_UNPRICED_LEGACY`
(`tests/test_pricing_coverage.py`) with the reason.

## Adding a model

1. Add the id to `routers/settings.py` (`CLAUDE_MODELS`, `OPENAI_MODELS` or `GROK_MODELS`).
2. Add the entry. Fields: `input`, `output`, `cache_read`, `cache_write_5m` (Anthropic only), optional
   `per_call.web_search` ($10 per 1,000 searches is `"0.01"`).
3. Long-context pricing goes in `tiers`, lowest first. `prompt_tokens_max` is inclusive and counts input +
   cached + cache-write tokens. A prompt above every tier uses the last one.
   - Haiku 5.5: 100,000. OpenAI GPT-6.x / 5.6 / 5.5 / 5.4: 272,000. xAI: 199,999 (">= 200k" is the higher tier).
4. Dated snapshots (`-2025-04-14`, `-20260101`) resolve to the base id automatically.
5. Bump `version`, run
   `cd backend && PYTHONPATH=. .venv/bin/pytest tests/test_pricing.py tests/test_pricing_coverage.py`
   and `python scripts/check_model_prices.py` (also runs from `docker-rebuild-local.sh`).
6. After deploy, `POST /api/usage/reprice` (admin) fills in rows that were stored as unpriced.

## Image Studio

The text model that drives the image tool is priced as a normal model. The image tool reports
`tool_usage.image_gen`; text input and image output use `gpt-image-*`, image input tokens use the
`gpt-image-*#image-input` entry (different rate).

## Known limits

- List price, not an invoice: batch/flex/fast tiers, data-residency uplifts and negotiated discounts are not modelled.
  Anthropic `speed: fast` and non-standard service tiers are flagged `estimated`.
- Gemini models have no entry (not in the catalog); their rows show as not priced.
- xAI server-side search tool fees and OpenAI cache-write fees are not modelled.
- Stopped OpenAI/Grok streams are estimates and exclude hidden reasoning tokens (a lower bound).
