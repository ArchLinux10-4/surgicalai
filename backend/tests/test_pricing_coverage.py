import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from routers.settings import CLAUDE_MODELS, OPENAI_MODELS, GROK_MODELS
from routers import images as images_router
from services.grok_provider import GROK_CONFIRMED_MODELS
from services import pipeline
from services.pricing import resolve

KNOWN_UNPRICED_LEGACY: dict[str, str] = {
    # Image tool models use per-image proxy; marked unverified until image metering ships.
}

def _all_required_ids():
    ids = {m["id"] for m in CLAUDE_MODELS + OPENAI_MODELS + GROK_MODELS}
    ids |= set(images_router.ALLOWED_IMAGE_MODELS)
    ids |= set(images_router.IMAGE_TOOL_MODELS.keys())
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
    assert not missing, f"Add model_prices.json entries for: {missing[:30]}"