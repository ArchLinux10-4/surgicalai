# Model pricing runbook

When adding a model to the SurgicalAI catalog:

1. Add the model id to `routers/settings.py` (`CLAUDE_MODELS`, `OPENAI_MODELS`, or `GROK_MODELS`).
2. Add a verified entry to `data/model_prices.json` with `source_url`, `verified_on`, and per-1M-token rates (`input`, `output`, `cache_read`, `cache_write_5m`).
3. Bump the top-level `version` field.
4. Run `cd backend && PYTHONPATH=. .venv/bin/pytest tests/test_pricing.py tests/test_pricing_coverage.py`.
5. Run `python3 scripts/check_model_prices.py` (also runs from `docker-rebuild-local.sh`).
6. After deploy, use `POST /api/usage/reprice` (admin) to backfill rows that were stored as unpriced.

List-price estimates are not invoices. Stopped OpenAI/Grok streams may be marked estimated.