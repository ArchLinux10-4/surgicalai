import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from routers.settings import CLAUDE_MODELS, OPENAI_MODELS, GROK_MODELS
from routers import images as images_router
from services.grok_provider import GROK_CONFIRMED_MODELS
from services import pipeline
from services.pricing import resolve

# Ids the app can send that the vendor pricing pages do not list. They are never guessed:
# their rows show as "not priced" until a verified price is added to model_prices.json.
# Adding a model here needs a reason; adding a model to the catalog without either a price or
# an entry here fails this test.
_NOT_ON_PRICING_PAGE = "not listed on the vendor pricing page (checked 2026-12-07); legacy reasoning-model id"
KNOWN_UNPRICED_LEGACY: dict[str, str] = {
    mid: _NOT_ON_PRICING_PAGE
    for mid in ("gpt-5.1-codex", "gpt-5.1-mini", "gpt-5.3", "o1", "o1-mini", "o1-preview", "o3-mini", "o4-mini")
}


def _all_required_ids():
    ids = {m["id"] for m in CLAUDE_MODELS + OPENAI_MODELS + GROK_MODELS}
    ids |= set(images_router.ALLOWED_IMAGE_MODELS)
    ids |= set(images_router.IMAGE_TOOL_MODELS.keys())
    # image tool: image-input tokens are priced under a companion id
    ids |= {f"{m}#image-input" for m in images_router.IMAGE_TOOL_MODELS}
    ids |= {
        "gpt-4.1", "gpt-4.1-mini", "claude-sonnet-5", "claude-sonnet-5-5",
        "claude-opus-4-6", "claude-sonnet-4-6", "gpt-5.6-terra", "grok-4.5",
    }
    ids |= set(GROK_CONFIRMED_MODELS)
    ids |= pipeline.NO_TEMPERATURE_MODELS | pipeline.REASONING_EFFORT_MODELS
    return sorted(ids)


def test_every_sendable_model_has_price_or_legacy_waiver():
    missing = []
    for mid in _all_required_ids():
        if mid in KNOWN_UNPRICED_LEGACY:
            continue
        p = resolve(mid)
        if p is None or p.unpriced:
            missing.append(mid)
    assert not missing, f"Add model_prices.json entries (from the vendor page) for: {missing[:30]}"


def test_waivers_are_not_stale():
    """A waived id that later gets a real price must be removed from the waiver list."""
    stale = [m for m in KNOWN_UNPRICED_LEGACY
             if (p := resolve(m)) is not None and not p.unpriced]
    assert not stale, f"Priced now; delete from KNOWN_UNPRICED_LEGACY: {stale}"
    unknown = [m for m in KNOWN_UNPRICED_LEGACY if m not in _all_required_ids()]
    assert not unknown, f"Waived ids the app no longer references: {unknown}"
