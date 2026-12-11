"""Embedding models the semantic index may use. Not the chat catalog."""
from dataclasses import dataclass

from services.offline.ollama_models import CatalogModel


@dataclass(frozen=True)
class EmbedModel:
    id: str
    label: str
    size_gb: float
    doc_prefix: str
    query_prefix: str


EMBED_MODELS = (
    EmbedModel("qwen3-embedding:0.6b", "Qwen3 Embedding 0.6B", 0.64, "",
               "Instruct: Given a question about a codebase, retrieve the code that answers it\nQuery: "),
    EmbedModel("nomic-embed-text", "Nomic Embed Text", 0.27,
               "search_document: ", "search_query: "),
)
# Step 8 (scripts/eval_semantic.py) confirms or changes this. Do not ship without that result.
DEFAULT_EMBED_MODEL = "qwen3-embedding:0.6b"


def embed_model(name):
    n = (name or "").strip().lower()
    return next((m for m in EMBED_MODELS if m.id.lower() == n), None)


def pull_entry(name):
    """A CatalogModel for the pull route. Never added to CATALOG."""
    m = embed_model(name)
    if m is None:
        return None
    return CatalogModel(m.id, m.label, "Semantic code search", m.size_gb)


def is_installed(model_id, tag_names):
    """Ollama lists `nomic-embed-text` as `nomic-embed-text:latest`."""
    names = {str(n).lower() for n in tag_names}
    return model_id.lower() in names or f"{model_id.lower()}:latest" in names


def is_embed_name(name):
    """True for an Ollama tag that is one of our embedding models (with or without :latest)."""
    n = (name or "").strip().lower()
    if n.endswith(":latest"):
        n = n[: -len(":latest")]
    return any(m.id.lower() == n for m in EMBED_MODELS)
