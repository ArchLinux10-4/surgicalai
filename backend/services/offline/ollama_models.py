import os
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
    # Thinking levels the model accepts; "off" is listed when it can be off.
    # Empty keeps think:false (or nothing) on every call.
    think_levels: tuple = ()
    think_default: str = ""
    # Sampling while thinking. ``sampling`` is the recipe with thinking off.
    think_sampling: tuple = ()
    # Other tags that are the same model.
    aliases: tuple = ()
    # Oldest Ollama that can run it.
    min_ollama: str = ""
    # Below this much memory the model loads but is very slow.
    slow_below_gb: int = 0
    # May read files and plans but never write or run anything.
    read_tools: bool = False
    # Documented context ceiling. 0 means no picker; the catalog pin stays.
    max_ctx: int = 0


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

# Thinking mode: the values both Qwen models ship with in the Ollama registry.
_QWEN_THINK_SAMPLING = (("temperature", 1.0), ("top_p", 0.95), ("top_k", 20))
# Muse Glimmer 1.5 registry values, used on every call.
_MUSE_SAMPLING = (("temperature", 1.0), ("top_p", 0.95), ("top_k", 64))

# Context for the large models: enough for agent work on a 32 GB Mac.
_LARGE_NUM_CTX = 32768

CATALOG = (
    CatalogModel(
        "qwen2.5-coder:7b",
        "Qwen2.5-Coder 7B",
        "Code-focused local model. Fast, the current default.",
        4.7,
        read_tools=True,
    ),
    CatalogModel(
        "hf.co/RootMonsteR/Qwen3-14B-Abliterated-GGUF:Q5_K_M",
        "Qwen3 14B Uncensored",
        "Uncensored (abliterated) general model. About 90% fewer refusals than stock Qwen3.",
        10.5,
        True,
        supports_think=True,
        read_tools=True,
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
        think_levels=("off", "low", "medium", "xhigh"),
        think_default="medium",
        think_sampling=_QWEN_THINK_SAMPLING,
        num_ctx=_LARGE_NUM_CTX,
        min_ollama="0.32.12",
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
        think_levels=("off", "low", "high", "xhigh"),
        think_default="low",
        think_sampling=_QWEN_THINK_SAMPLING,
        num_ctx=_LARGE_NUM_CTX,
        min_ollama="0.40.21",
        slow_below_gb=48,
    ),
    CatalogModel(
        "muse-glimmer-1.5:30b-q4_K",
        "Muse Glimmer 1.5 30B",
        "Meta's local agent model. Reads your files, the open folder and images, and can "
        "propose changes and run approved commands. Needs a Mac with 32 GB of memory.",
        19.2,
        large=True,
        min_ram_gb=32,
        tools=True,
        sampling=_MUSE_SAMPLING,
        supports_think=True,
        think_levels=("low", "medium", "high", "xhigh"),
        think_default="medium",
        think_sampling=_MUSE_SAMPLING,
        num_ctx=_LARGE_NUM_CTX,
        aliases=("muse-glimmer-1.5:30b", "muse-glimmer-1.5:latest", "muse-glimmer-1.5"),
        min_ollama="0.40.26",
        max_ctx=1_048_576,
    ),
)
_UNCENSORED_REPO = "hf.co/rootmonster/qwen3-14b-abliterated-gguf"


THINK_LADDER = ("off", "low", "medium", "high", "xhigh")


def lookup(name: str):
    n = (name or "").strip().lower()
    return next(
        (m for m in CATALOG if m.id.lower() == n or n in (a.lower() for a in m.aliases)), None)


def bare_model_name(model: str) -> str:
    raw = (model or "").strip()
    if raw.lower().startswith("ollama:"):
        raw = raw[len("ollama:"):].strip()
    return raw


def tools_supported(model: str) -> bool:
    entry = lookup(bare_model_name(model))
    return bool(entry and entry.tools)


def read_tools_only(model: str) -> bool:
    """A model offered the reading tools only. Its editing path stays the rewrite."""
    entry = lookup(bare_model_name(model))
    return bool(entry and entry.read_tools and not entry.tools)


def sampling_options(model: str, *, thinking: bool = False) -> dict:
    entry = lookup(bare_model_name(model))
    if not entry:
        return {}
    return dict(entry.think_sampling if thinking and entry.think_sampling else entry.sampling)


def think_level(model: str, chosen: str = "", *, background: bool = False):
    """The thinking level to send, or None for a model without levels.

    ``background`` is work nobody reads the reasoning of (summaries, memory,
    rewrites): off where the model allows it, else its lowest level. A chosen
    level the model lacks is rounded to the nearest one, downwards on a tie.
    """
    entry = lookup(bare_model_name(model))
    if not entry or not entry.think_levels:
        return None
    levels = entry.think_levels
    if background:
        return levels[0]
    want = (chosen or "").strip().lower()
    if want not in THINK_LADDER:
        return entry.think_default
    at = THINK_LADDER.index(want)
    return min(levels, key=lambda lv: (abs(THINK_LADDER.index(lv) - at), THINK_LADDER.index(lv)))


def always_samples(model: str) -> bool:
    """A model that cannot turn thinking off uses its own sampling on every call."""
    entry = lookup(bare_model_name(model))
    return bool(entry and entry.think_levels and "off" not in entry.think_levels)


def host_ram_gb():
    """This machine's memory, or None when it cannot be known (inside Docker)."""
    if os.environ.get("SURGICALAI_IN_DOCKER") == "1" or os.path.isfile("/.dockerenv"):
        return None
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except (ValueError, OSError, AttributeError):
        return None


def slow_warning(model: str, ram_gb) -> str:
    entry = lookup(bare_model_name(model))
    if not entry or not entry.slow_below_gb or ram_gb is None or ram_gb >= entry.slow_below_gb:
        return ""
    return f"Will be very slow on this Mac: the model is {entry.size_gb:g} GB."


def _version_tuple(text: str) -> tuple:
    parts = []
    for piece in (text or "").split("-", 1)[0].split("."):
        if not piece.isdigit():
            break
        parts.append(int(piece))
    return tuple(parts)


def outdated_ollama(model: str, version: str) -> str:
    """Why this Ollama cannot run the model, or "". An unreadable version passes."""
    entry = lookup(bare_model_name(model))
    if not entry or not entry.min_ollama:
        return ""
    have = _version_tuple(version)
    if not have or have == (0, 0, 0) or have >= _version_tuple(entry.min_ollama):
        return ""
    return (
        f"{entry.label} needs Ollama {entry.min_ollama} or newer. This Ollama is {version}. "
        "Update Ollama, then try again."
    )


def installed_tag(entry: CatalogModel, installed) -> str:
    """The name Ollama has this catalog model under, or "" when not downloaded."""
    names = {str(n).strip().lower() for n in installed or []}
    return next((t for t in (entry.id, *entry.aliases) if t.lower() in names), "")


def catalog_num_ctx(model: str) -> int:
    entry = lookup(bare_model_name(model))
    return int(entry.num_ctx) if entry and entry.num_ctx else 0


# Picker floor: the large-model catalog pin, which is also the default.
_CTX_MIN = 32768

# Comfort caps for Muse Glimmer 1.5, not a hard memory limit. Measured on an
# M5 Max 48 GB (oMLX 0.8.9, 4-bit, drafter off): 21.0 tok/s / 17.1 GB at 32k,
# 19.9 tok/s / 18.0 GB at 64k, 18.6 tok/s / 19.6 GB at 128k. KV cache stays
# small because 39 of 52 layers keep a 2048-token sliding window.
_SAFE_CTX_LADDER = (
    (32.5, 65536),
    (48.0, 262144),
    (64.0, 524288),
)


def ctx_bounds(model: str, ram_gb):
    """(min, safe_max, hard_max) for a model with a known ceiling, else None.

    ``safe_max`` is the RAM-tiered comfort cap. Values above it still fit
    under ``hard_max`` and need an explicit confirmation before they are saved.
    Unknown RAM (Docker) leaves ``safe_max`` at ``hard_max``.
    """
    entry = lookup(bare_model_name(model))
    if not entry or not entry.max_ctx:
        return None
    hard_max = int(entry.max_ctx)
    lo = min(_CTX_MIN, hard_max)
    if ram_gb is None:
        safe = hard_max
    else:
        safe = hard_max
        for cap_ram, cap_ctx in _SAFE_CTX_LADDER:
            if ram_gb <= cap_ram:
                safe = min(cap_ctx, hard_max)
                break
    return (lo, safe, hard_max)


def model_supports_think(model: str) -> bool:
    """Whether to send think:false. Unknown qwen3 names keep the old name match."""
    entry = lookup(bare_model_name(model))
    if entry is not None:
        return bool(entry.supports_think)
    return "qwen3" in (model or "").lower()


_HISTORY_TOOL_TAGS = frozenset(
    {"qwen3.8:27b", "qwen4:35b-a3b-q4_K_M", "muse-glimmer-1.5:30b-q4_K"})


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
    ram = host_ram_gb()
    for entry in CATALOG:
        seen.update(t.lower() for t in (entry.id, *entry.aliases))
        tag = installed_tag(entry, installed)
        ready = bool(tag)
        if entry.large and not ready:
            continue
        description = entry.description if ready else f"{entry.description} Not downloaded yet."
        if warning := slow_warning(entry.id, ram):
            description = f"{warning} {description}"
        models.append({
            "id": f"ollama:{tag or entry.id}",
            "name": entry.label,
            "role": "architect",
            "description": description,
            "provider": "ollama",
            "cost": 0,
            "installed": ready,
            "tools": entry.tools,
            "large": entry.large,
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
            "tools": False,
            "large": False,
        })
    return models


def is_uncensored(model: str) -> bool:
    return (model or "").strip().lower().startswith(_UNCENSORED_REPO)
