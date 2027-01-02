"""Embedding model table and the pull route that downloads those models."""
import asyncio
import json
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from routers import settings as settings_router
from services.offline.ollama_models import CATALOG, lookup, offline_model_choices
from services.semantic_models import (
    DEFAULT_EMBED_MODEL, EMBED_MODELS, embed_model, is_embed_name, is_installed, pull_entry,
)


def test_pull_entry_resolves_embed_models_and_rejects_the_rest():
    entry = pull_entry("qwen3-embedding:0.6b")
    assert entry.id == "qwen3-embedding:0.6b" and entry.size_gb == 0.64
    assert pull_entry("  NOMIC-EMBED-TEXT ").id == "nomic-embed-text"
    assert pull_entry("evil-model") is None
    assert pull_entry("") is None


def test_default_model_is_in_the_table_and_prefixes_live_next_to_the_id():
    m = embed_model(DEFAULT_EMBED_MODEL)
    assert m is not None
    nomic = embed_model("nomic-embed-text")
    assert nomic.doc_prefix == "search_document: " and nomic.query_prefix == "search_query: "


def test_is_installed_handles_the_latest_suffix():
    assert is_installed("nomic-embed-text", ["nomic-embed-text:latest"])
    assert is_installed("qwen3-embedding:0.6b", ["Qwen3-Embedding:0.6b"])
    assert not is_installed("nomic-embed-text", ["qwen2.5-coder:7b"])
    assert not is_installed("nomic-embed-text", [])


def test_embedding_models_never_enter_the_chat_catalog_or_picker():
    ids = {m.id.lower() for m in EMBED_MODELS}
    assert not ids & {c.id.lower() for c in CATALOG}
    assert all(lookup(i) is None for i in ids)
    assert not any(m["id"].split("ollama:", 1)[1].lower() in ids for m in offline_model_choices([]))


def test_an_installed_embedding_model_is_not_offered_as_a_chat_model():
    # offline_model_choices appends every installed Ollama model; an embedder cannot chat.
    picked = offline_model_choices(["qwen3-embedding:0.6b", "nomic-embed-text:latest", "llama3:8b"])
    names = [m["id"] for m in picked]
    assert "ollama:llama3:8b" in names
    assert not any("embed" in n for n in names)
    assert is_embed_name("nomic-embed-text:latest") and not is_embed_name("llama3:8b")


class _FakeStream:
    status_code = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    async def aiter_lines(self):
        yield json.dumps({"status": "success"})

    async def aread(self):
        return b""


def _fake_client(posted):
    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        def stream(self, method, url, json=None):
            posted.append((url, json))
            return _FakeStream()

    return lambda **k: FakeClient()


def _drain(resp):
    async def go():
        return [p async for p in resp.body_iterator]
    return asyncio.run(go())


@pytest.mark.ollama_down
def test_pull_route_downloads_an_embedding_model_and_starts_ollama_first(monkeypatch):
    monkeypatch.setattr(settings_router, "USE_POSTGRES", False)
    settings_router._PULLS.clear()
    posted, started = [], []
    monkeypatch.setattr(settings_router.httpx, "AsyncClient", _fake_client(posted))
    import services.offline.bundled_ollama as bo
    monkeypatch.setattr(bo, "ensure_started", lambda base, **k: started.append(base) or True)

    resp = asyncio.run(settings_router.ollama_pull(
        {"name": "qwen3-embedding:0.6b", "base_url": "http://127.0.0.1:11434"}))
    _drain(resp)
    assert started == ["http://127.0.0.1:11434"]
    assert posted[0][0].endswith("/api/pull")
    assert posted[0][1]["model"] == "qwen3-embedding:0.6b"


def test_pull_route_still_rejects_unknown_models_without_starting_ollama(monkeypatch):
    monkeypatch.setattr(settings_router, "USE_POSTGRES", False)
    import services.offline.bundled_ollama as bo
    monkeypatch.setattr(bo, "ensure_started", lambda base, **k: pytest.fail("must not start"))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(settings_router.ollama_pull({"name": "evil-model"}))
    assert exc.value.status_code == 400


def test_a_duplicate_embedding_download_is_rejected_before_ollama_is_started(monkeypatch):
    monkeypatch.setattr(settings_router, "USE_POSTGRES", False)
    import services.offline.bundled_ollama as bo
    monkeypatch.setattr(bo, "ensure_started", lambda base, **k: pytest.fail("must not start"))
    settings_router._PULLS.add("nomic-embed-text")
    try:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(settings_router.ollama_pull(
                {"name": "nomic-embed-text", "base_url": "http://127.0.0.1:11434"}))
        assert exc.value.status_code == 409
    finally:
        settings_router._PULLS.discard("nomic-embed-text")
