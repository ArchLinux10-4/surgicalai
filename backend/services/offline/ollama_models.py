from dataclasses import dataclass

from .local_only import is_cloud_name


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
    # Client sampling overrides. Empty leaves the Modelfile / Ollama default.
    sampling: tuple = ()
    # 0 means use the ollama_num_ctx setting.
    num_ctx: int = 0
    # Send think:false only when the model accepts the parameter.
    # A model that does not support thinking returns 400 if it is sent.
    supports_think: bool = False


# Qwen3.8 instruct (think-off) recipe. Ollama keeps thinking-mode defaults
# unless the client sends these (HF Qwen3.8-27B card).
_QWEN38_SAMPLING = (
    ("temperature", 0.7),
    ("top_p", 0.8),
    ("top_k", 20),
    ("min_p", 0),
    ("presence_penalty", 1.5),
    ("repeat_penalty", 1.0),
)

# Qwen4 35B-A3B card, non-thinking mode: the same values as Qwen3.8.
_QWEN4_SAMPLING = _QWEN38_SAMPLING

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
        supports_think=True,
    ),
    CatalogModel(
        "qwen3.8:27b",
        "Qwen3.8 27B",
        "Reads your files and the open folder and can propose new files. "
        "Needs a Mac with 32 GB of memory.",
        18.0,
        large=True,
        min_ram_gb=32,
        tools=True,
        sampling=_QWEN38_SAMPLING,
        supports_think=True,
    ),
    # The exact GGUF tag: the plain Qwen4 tag resolves to an MLX build on
    # Apple Silicon that does not fit a 32 GB Mac.
    CatalogModel(
        "qwen4:35b-a3b-q4_K_M",
        "Qwen4 35B-A3B",
        "Reads your files and the open folder and can propose changes and new files. "
        "Needs a Mac with 32 GB of memory.",
        37.0,
        large=True,
        min_ram_gb=32,
        tools=True,
        sampling=_QWEN4_SAMPLING,
        supports_think=True,
    ),
)
_UNCENSORED_REPO = "hf.co/rootmonster/qwen3-14b-abliterated-gguf"


def lookup(name: str):
    n = (name or "").strip().lower()
    return next((m for m in CATALOG if m.id.lower() == n), None)


def bare_model_name(model: str) -> str:
    raw = (model or "").strip()
    if raw.lower().startswith("ollama:"):
        raw = raw[len("ollama:"):].strip()
    return raw


def tools_supported(model: str) -> bool:
    entry = lookup(bare_model_name(model))
    return bool(entry and entry.tools)


def sampling_options(model: str) -> dict:
    entry = lookup(bare_model_name(model))
    return dict(entry.sampling) if entry and entry.sampling else {}


def catalog_num_ctx(model: str) -> int:
    entry = lookup(bare_model_name(model))
    return int(entry.num_ctx) if entry and entry.num_ctx else 0


def model_supports_think(model: str) -> bool:
    """Whether to send think:false. Unknown qwen3 names keep the old name match."""
    entry = lookup(bare_model_name(model))
    if entry is not None:
        return bool(entry.supports_think)
    return "qwen3" in (model or "").lower()


_HISTORY_TOOL_TAGS = frozenset({"qwen3.8:27b", "qwen4:35b-a3b-q4_K_M"})


def history_tool_supported(model: str) -> bool:
    # Scoped to exact tags; other models keep today's tool set.
    entry = lookup(bare_model_name(model))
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
        if is_embed_name(raw) or is_cloud_name(raw):
            continue  # embeddings cannot chat; cloud models are not offline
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
