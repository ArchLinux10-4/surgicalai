import re

from .registry import Guide

GUIDE = Guide(
    id='api_reliability', title='API reliability', match='message', path_globs=(),
    message_patterns=tuple(re.compile(p, re.I) for p in (
        r'\b(?:webhooks?|sdks?|rate limits?|idempotenc[ey]|background (?:jobs?|workers?|processing)|retry policies|retries|streaming responses?)\b',
        r'\b(?:api|rest|graphql|provider|http) (?:integrations?|endpoints?|calls?|requests?|responses?|contracts?|timeouts?|clients?|streaming|errors?)\b',
        r'\b(?:integrate|switch|replace|change|migrate|retry|stream)\s+(?:(?:the|to|failed|ai|model|payment)\s+)*(?:providers?|payments?|requests?|api|stripe|openai|anthropic|responses?)\b',
    )),
    body="""Trace callers and existing request, response and error contracts. Check official docs against installed SDK versions; preserve compatibility. Handle timeouts, cancellation, partial streams, rate limits and provider errors. Bound retries to transient failures and safe operations; deduplicate webhooks and verify idempotency before retrying side effects. Preserve billing, usage and telemetry; never silently switch models or providers. Test failure and duplicate delivery paths as relevant without live charges.""",
)
