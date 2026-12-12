from dataclasses import dataclass


@dataclass(frozen=True)
class CatalogModel:
    id: str
    label: str
    description: str
    size_gb: float
    uncensored: bool = False
    large: bool = False
    min_ram_gb: int = 0
    tools: bool = False


CATALOG = (
    CatalogModel(
        "qwen2.5-coder:7b",
        "Qwen2.5-Coder 7B",
        "Code-focused local model. Fast, the current default.",
        4.7,
    ),
    CatalogModel(
        "hf.co/RootMonsteR/Qwen3-14B-Abliterated-GGUF:Q5_K_M",
        "Qwen3 14B Uncensored",
        "Uncensored (abliterated) general model. About 90% fewer refusals than stock Qwen3.",
        10.5,
        True,
    ),
    CatalogModel(
        "qwen3.8:27b",
        "Qwen3.8 27B",
        "Largest local model here. Reads your files and the open folder and can propose new files. "
        "Needs a Mac with 32 GB of memory.",
        18.0,
        large=True,
        min_ram_gb=32,
        tools=True,
    ),
)
_UNCENSORED_REPO = "hf.co/rootmonster/qwen3-14b-abliterated-gguf"


def lookup(name: str):
    n = (name or "").strip().lower()
    return next((m for m in CATALOG if m.id.lower() == n), None)


def tools_supported(model: str) -> bool:
    raw = (model or "").strip()
    if raw.lower().startswith("ollama:"):
        raw = raw[len("ollama:"):].strip()
    entry = lookup(raw)
    return bool(entry and entry.tools)


_HISTORY_TOOL_TAGS = frozenset({"qwen3.8:27b"})


def history_tool_supported(model: str) -> bool:
    # Scoped to one tag for this release; other models keep today's tool set.
    raw = (model or "").strip()
    if raw.lower().startswith("ollama:"):
        raw = raw[len("ollama:"):].strip()
    entry = lookup(raw)
    return bool(entry and entry.tools and entry.id in _HISTORY_TOOL_TAGS)


def offline_model_choices(installed_names):
    """Models the chat picker can select while offline mode is on.

    The catalog is always included, even when nothing is downloaded yet.
    An empty Ollama tag list must not leave the picker blank.
    """
    installed = {str(n).strip().lower() for n in (installed_names or []) if str(n).strip()}
    models = []
    seen = set()
    for entry in CATALOG:
        seen.add(entry.id.lower())
        ready = entry.id.lower() in installed
        if entry.large and not ready:
            continue
        models.append({
            "id": f"ollama:{entry.id}",
            "name": entry.label,
            "role": "architect",
            "description": entry.description if ready else f"{entry.description} Not downloaded yet.",
            "provider": "ollama",
            "cost": 0,
            "installed": ready,
        })
    from services.semantic_models import is_embed_name  # lazy: that module imports this one

    for name in installed_names or []:
        raw = str(name).strip()
        if not raw or raw.lower() in seen:
            continue
        if is_embed_name(raw):
            continue  # an embedding model cannot chat; it belongs to semantic search
        seen.add(raw.lower())
        models.append({
            "id": f"ollama:{raw}",
            "name": raw,
            "role": "architect",
            "description": "Installed local model",
            "provider": "ollama",
            "cost": 0,
            "installed": True,
        })
    return models


def is_uncensored(model: str) -> bool:
    return (model or "").strip().lower().startswith(_UNCENSORED_REPO)
