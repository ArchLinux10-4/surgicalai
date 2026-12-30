"""Settings & API key management router — per-user encrypted key storage."""
import json
import os
import shutil
import httpx
import threading
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from models.schemas import LocalAllowlistUpdate, SettingsUpdate, SettingsResponse
from database import get_all_settings, set_setting, get_setting, set_user_api_key, get_user_api_key, _dlog, USE_POSTGRES
from crypto_utils import encrypt_api_key, decrypt_api_key

# Settings that control server-side infrastructure (not just per-user UI
# preferences) — changing these can affect every user on the instance, so
# they require admin ON HOSTED (Postgres/Railway) instances. workspace_path
# in particular is the trust root for the entire file browser sandbox (see
# routers/files.py:_safe_path) — a non-admin able to repoint it on a shared
# hosted instance could read/write anywhere the process can.
#
# On a local/SQLite install this restriction is unnecessary friction with no
# security benefit: the install is inherently single-user (one person, one
# machine, one folder) by the nature of how it's run, so the gate is skipped
# there. See browse_directory() below for the matching rationale.
_ADMIN_ONLY_SETTINGS = {"workspace_path"}

router = APIRouter()

# Catalog entries for GET /models (also imported by pricing coverage tests).
# Removed from the picker (do not re-add). Saved selections resolve on read
# via model_capabilities.resolve_legacy_picker_id.
#   claude-opus-4-1   retired 2026-08-05
#   claude-sonnet-4-5 retired 2026-11-30
#   claude-opus-4-5   delisted early; API retires 2027-01-22
#   claude-haiku-4-5  delisted by product decision (still active at Anthropic)
CLAUDE_MODELS = [
    {"id": "claude-fable-5-2", "name": "Claude Fable 5.2", "role": "architect",
     "description": "Demanding long-horizon agents — ⚠️ Premium ($8/$40 per M tokens)", "provider": "anthropic", "cost": 4},
    {"id": "claude-fable-5-1", "name": "Claude Fable 5.1", "role": "architect",
     "description": "Most capable — long-horizon agents — ⚠️ Premium ($10/$50 per M tokens)", "provider": "anthropic", "cost": 4},
    {"id": "claude-opus-5-5", "name": "Claude Opus 5.5", "role": "architect",
     "description": "Recommended for most work — long-running agentic coding ($4/$20)", "provider": "anthropic", "cost": 3},
    {"id": "claude-opus-5", "name": "Claude Opus 5", "role": "architect",
     "description": "Complex agentic coding — powerful for multi-file work", "provider": "anthropic", "cost": 4},
    {"id": "claude-fable-5", "name": "Claude Fable 5", "role": "architect",
     "description": "Prior Fable — ⚠️ Premium pricing ($10/$50 per M tokens)", "provider": "anthropic", "cost": 4},
    {"id": "claude-opus-4-8", "name": "Claude Opus 4.8", "role": "architect",
     "description": "Complex agentic coding — powerful for multi-file work", "provider": "anthropic", "cost": 4},
    {"id": "claude-sonnet-5-6", "name": "Claude Sonnet 5.6", "role": "architect",
     "description": "Newest Sonnet — same $2/$10 price as Sonnet 5.5", "provider": "anthropic", "cost": 2},
    {"id": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5", "role": "architect",
     "description": "~30% faster and up to 30% fewer tokens per task than Sonnet 5 — same $2/$10 price", "provider": "anthropic", "cost": 2},
    {"id": "claude-sonnet-5", "name": "Claude Sonnet 5", "role": "architect",
     "description": "Best speed + intelligence balance — recommended for most tasks", "provider": "anthropic", "cost": 2},
    {"id": "claude-opus-4-7", "name": "Claude Opus 4.7", "role": "architect",
     "description": "High-capability Opus — strong for large, multi-step changes", "provider": "anthropic", "cost": 3},
    {"id": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6", "role": "architect",
     "description": "Fast, intelligent — proven and reliable", "provider": "anthropic", "cost": 2},
    {"id": "claude-opus-4-6", "name": "Claude Opus 4.6", "role": "architect",
     "description": "Capable Opus — great for complex, multi-file changes", "provider": "anthropic", "cost": 3},
    {"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5", "role": "architect",
     "description": "Fastest — high-volume latency-sensitive work (from $0.10/$0.50 per M tokens)", "provider": "anthropic", "cost": 1},
]

OPENAI_MODELS = [
    {"id": "gpt-6.3-astra", "name": "GPT-6.3 Astra", "role": "architect",
     "description": "OpenAI flagship — hardest coding, design & research, 1.05M context ($8/$40 per M tokens)", "provider": "openai", "cost": 4},
    {"id": "gpt-6.2-astra", "name": "GPT-6.2 Astra", "role": "architect",
     "description": "Most capable GPT — hardest end-to-end work ($10/$50 per M tokens)", "provider": "openai", "cost": 4},
    {"id": "gpt-6.2-sol", "name": "GPT-6.2 Sol", "role": "architect",
     "description": "Everyday coding & agents — Responses API for tools ($2/$10)", "provider": "openai", "cost": 2},
    {"id": "gpt-6.1-terra", "name": "GPT-6.1 Terra", "role": "architect",
     "description": "Visual reasoning, computer use, clear writing ($2/$10)", "provider": "openai", "cost": 2},
    {"id": "gpt-6-astra", "name": "GPT-6 Astra", "role": "architect",
     "description": "Most capable GPT — hardest end-to-end work ($10/$50)", "provider": "openai", "cost": 4},
    {"id": "gpt-6-sol", "name": "GPT-6 Sol", "role": "architect",
     "description": "Complex coding & agents — 1.05M context ($2/$10)", "provider": "openai", "cost": 2},
    {"id": "gpt-6-luna", "name": "GPT-6 Luna", "role": "architect",
     "description": "Efficient high-volume — 1.05M context ($0.10/$0.50)", "provider": "openai", "cost": 1},
    {"id": "gpt-5.5", "name": "GPT-5.5", "role": "architect",
     "description": "Prior GPT flagship — powerful general-purpose model", "provider": "openai", "cost": 2},
    {"id": "gpt-5.6-sol", "name": "GPT-5.6 Sol", "role": "architect",
     "description": "Frontier reasoning — hardest problems, 1M context", "provider": "openai", "cost": 3},
    {"id": "gpt-5.6-terra", "name": "GPT-5.6 Terra", "role": "architect",
     "description": "Balanced reasoning — 2× cheaper than Sol, 1M context", "provider": "openai", "cost": 2},
    {"id": "gpt-5.6-luna", "name": "GPT-5.6 Luna", "role": "architect",
     "description": "Fast reasoning — 5× cheaper than Sol, 1M context", "provider": "openai", "cost": 1},
]

GROK_MODELS = [
    {"id": "grok-4.7", "name": "Grok 4.7", "role": "architect",
     "description": "xAI recommended coding/agents — 500K context ($2/$6)",
     "provider": "grok", "cost": 2},
    {"id": "grok-4.6", "name": "Grok 4.6", "role": "architect",
     "description": "xAI frontier coding/agents — 500K context ($2/$6, same as 4.7)",
     "provider": "grok", "cost": 2},
    {"id": "grok-4.5", "name": "Grok 4.5", "role": "architect",
     "description": "xAI reasoning — 500K context ($2/$6 per M tokens)",
     "provider": "grok", "cost": 2},
]


def _saved_effort(raw) -> str:
    """Return a stored effort level, or "" when the user left it on Default."""
    from services.model_capabilities import is_valid_effort
    text = str(raw or "").strip().lower()
    return text if is_valid_effort(text) else ""


def _saved_context_window(raw) -> int:
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError):
        return 0


def _offline_model_for_ctx(updates: dict) -> str:
    """The local model a context-window save applies to."""
    architect = str(updates.get("architect_model") or get_setting("architect_model", "") or "")
    if architect.startswith("ollama:"):
        return architect[len("ollama:"):].strip()
    return str(updates.get("ollama_model") or get_setting("ollama_model", "qwen2.5-coder:7b") or "")


def _context_picker_ids() -> set[str]:
    return {row["id"] for row in CLAUDE_MODELS + OPENAI_MODELS + GROK_MODELS}


def _with_effort(models: list) -> list:
    """Copy catalog rows and attach model-specific settings metadata.

    The module-level CLAUDE_MODELS / OPENAI_MODELS / GROK_MODELS lists are shared
    with tests, so this never mutates them.
    """
    from services.model_capabilities import (
        app_default_effort, effort_levels, vendor_default_effort,
    )
    from services.context_guard import context_budget_bounds
    out = []
    for model in models:
        row = dict(model)
        row["effort_levels"] = effort_levels(model["id"])
        row["effort_default"] = app_default_effort(model["id"])
        row["effort_vendor_default"] = vendor_default_effort(model["id"])
        bounds = context_budget_bounds(model["id"])
        if bounds is not None:
            row["context_budget"] = {"app_minimum": bounds[0], "model_maximum": bounds[1]}
        out.append(row)
    return out


def _safe_rounds(raw) -> int:
    try:
        return max(0, int(raw if raw not in (None, "") else 0))
    except (TypeError, ValueError):
        return 0


def _get_user_id(request: Request) -> str:
    """Extract user_id from JWT middleware. Returns empty string if unauthenticated."""
    return getattr(request.state, "user_id", "") or ""


def _resolve_api_key(user_id: str, key_type: str) -> str:
    """Get the decrypted API key for a user. Per-user only — no global fallback."""
    if user_id:
        encrypted = get_user_api_key(user_id, key_type)
        if encrypted:
            try:
                return decrypt_api_key(encrypted)
            except Exception:
                _dlog("api_key_decrypt_failed", user_id=user_id, key_type=key_type)
    return ""


@router.get("", response_model=SettingsResponse)
def get_settings(request: Request):
    s = get_all_settings()
    user_id = _get_user_id(request)

    # Per-user keys only — no global/shared keys
    has_openai = bool(_resolve_api_key(user_id, "openai"))
    has_anthropic = bool(_resolve_api_key(user_id, "anthropic"))
    from services.model_capabilities import resolve_legacy_picker_id
    from services.context_guard import saved_context_budget

    return SettingsResponse(
        openai_api_key_set=has_openai,
        anthropic_api_key_set=has_anthropic,
        architect_model=resolve_legacy_picker_id(s.get("architect_model", "claude-sonnet-5")),
        surgeon_model=resolve_legacy_picker_id(s.get("surgeon_model", "claude-sonnet-5")),
        temperature_architect=float(s.get("temperature_architect", "0.3")),
        temperature_surgeon=float(s.get("temperature_surgeon", "0.1")),
        confidence_threshold=int(s.get("confidence_threshold", "7")),
        auto_backup=s.get("auto_backup", "true").lower() == "true",
        theme=s.get("theme", "dark"),
        font_size=int(s.get("font_size", "14")),
        workspace_path=s.get("workspace_path", ""),
        ollama_enabled=s.get("ollama_enabled", "false").lower() == "true",
        ollama_base_url=s.get("ollama_base_url", "http://localhost:11434"),
        ollama_model=s.get("ollama_model", "qwen2.5-coder:7b"),
        web_search_enabled=s.get("web_search_enabled", "true").lower() == "true",
        git_agent_tools=get_setting("git_agent_tools", "true").lower() == "true",
        local_agent_tools=get_setting("local_agent_tools", "true").lower() == "true",
        qa_enabled=str(s.get("qa_enabled", "1")).strip().lower() in ("1", "true", "yes", "on"),
        qa_auto_fix_rounds=_safe_rounds(s.get("qa_auto_fix_rounds", "1")),
        qa_diff_first=str(s.get("qa_diff_first", "1")).strip().lower() in ("1", "true", "yes", "on"),
        is_hosted=USE_POSTGRES,
        reasoning_effort=_saved_effort(s.get("reasoning_effort", "")),
        offline_thinking=s.get("offline_thinking", ""),
        offline_context_window=_saved_context_window(s.get("offline_context_window")),
        context_budgets={
            model: budget for model in sorted(_context_picker_ids())
            if (budget := saved_context_budget(model, user_id, settings=s)) is not None
        },
    )


@router.post("")
def update_settings(req: SettingsUpdate, request: Request):
    updates = req.model_dump(exclude_none=True)
    budget_updates = updates.pop("context_budget_updates", {})
    ctx_confirmed = bool(updates.pop("offline_context_window_confirmed", False))
    user_id = _get_user_id(request)
    is_admin = getattr(request.state, "is_admin", False)

    # Admin-only gating only matters on hosted (multi-tenant) instances —
    # workspace_path is the trust root for the file browser sandbox and a
    # non-admin repointing it there could read/write anywhere the shared
    # process can reach. A local/SQLite install is inherently single-user
    # (one person, one machine, one folder), so there's no multi-tenant risk
    # and this restriction would just be friction with no security benefit.
    if USE_POSTGRES and not is_admin:
        for admin_key in _ADMIN_ONLY_SETTINGS.intersection(updates.keys()):
            current_val = get_setting(admin_key, "")
            if str(updates[admin_key]) != current_val:
                _dlog("settings_admin_only_rejected", user_id=user_id, key=admin_key,
                       submitted=str(updates[admin_key]), current=current_val)
                raise HTTPException(
                    status_code=403,
                    detail=f"Admin access required to change: {admin_key}"
                )
            # Value unchanged — silently drop it so we don't re-write
            del updates[admin_key]

    from services.context_guard import context_budget_bounds, context_budget_setting_key
    picker_ids = _context_picker_ids()
    if budget_updates and not user_id:
        raise HTTPException(status_code=401, detail="Sign in to save context budgets.")
    for model, budget in budget_updates.items():
        bounds = context_budget_bounds(model) if model in picker_ids else None
        if bounds is None:
            raise HTTPException(status_code=422, detail="Context budget is not available for the selected model.")
        if budget is not None and not bounds[0] <= budget <= bounds[1]:
            raise HTTPException(status_code=422, detail=f"{model} context budget must be between {bounds[0]:,} and {bounds[1]:,} tokens.")

    if "offline_context_window" in updates:
        from services.offline.ollama_models import ctx_bounds, lookup, bare_model_name
        ctx_val = int(updates["offline_context_window"])
        model = _offline_model_for_ctx(updates)
        bounds = ctx_bounds(model, _host_ram_gb())
        unchanged = ctx_val == _saved_context_window(get_setting("offline_context_window", ""))
        # Hosted has no Ollama, and an unchanged value was checked when it was
        # saved. Neither may fail the rest of the settings save.
        if USE_POSTGRES or unchanged or (ctx_val and bounds is None):
            del updates["offline_context_window"]
        elif ctx_val:
            lo, safe, hard = bounds
            label = lookup(bare_model_name(model)).label
            if not lo <= ctx_val <= hard:
                raise HTTPException(
                    status_code=422,
                    detail=f"{label} context must be between {lo:,} and {hard:,} tokens.",
                )
            if ctx_val > safe and not ctx_confirmed:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"{label} context of {ctx_val:,} tokens is above the "
                        f"{safe:,}-token comfort cap for this Mac. Confirm to use it anyway."
                    ),
                )

    from services.model_capabilities import resolve_legacy_picker_id
    for _k in ("architect_model", "surgeon_model"):
        if _k in updates:
            updates[_k] = resolve_legacy_picker_id(updates[_k])

    for key, val in updates.items():
        if key == "ollama_enabled":
            val = "true" if str(val).lower() in ("1", "true", "yes", "on") else "false"
        if key == "workspace_path":
            old_val = get_setting("workspace_path", "")
            _dlog("settings_workspace_path_changed", user_id=user_id, old_value=old_val, new_value=str(val))
        set_setting(key, str(val))

    for model, budget in budget_updates.items():
        set_setting(context_budget_setting_key(user_id, model), "" if budget is None else str(budget))

    keys = list(updates.keys()) + (["context_budget_updates"] if budget_updates else [])
    _dlog("settings_updated", user_id=user_id, keys=keys)
    return {"ok": True, "updated": keys}


def _open_directory_dialog(result: dict) -> None:
    """Run on a background thread — the OS folder picker blocks until the
    user closes the dialog, so it must never run on the FastAPI event loop.

    Shared with Open Folder (services/folder_picker.py). macOS uses
    AppleScript because tkinter from a non-main thread often never appears.
    """
    from services.folder_picker import open_directory_dialog
    open_directory_dialog(result, "Select SurgicalAI workspace folder")


@router.get("/local-agent")
def local_agent_status(request: Request):
    """Whether the Mac helper is up, and the commands this user always allows."""
    from services.folder_picker import helper_reachable
    from services.local_exec import load_allowlist, local_agent_enabled
    user_id = _get_user_id(request)
    return {
        "enabled": local_agent_enabled(),
        "helper": bool(helper_reachable()),
        "rules": [" ".join(rule) for rule in load_allowlist(user_id)],
    }


@router.put("/local-allowlist")
def replace_local_allowlist(body: LocalAllowlistUpdate, request: Request):
    from services.local_exec import save_allowlist
    raw = body.rules
    rules = []
    if isinstance(raw, list):
        for item in raw:
            parts = str(item or "").split()
            if parts:
                rules.append(parts)
    save_allowlist(_get_user_id(request), rules)
    return {"ok": True, "rules": [" ".join(rule) for rule in rules]}


@router.post("/browse-directory")
def browse_directory(request: Request):
    """Open a native OS folder picker on the machine running this backend and
    return the absolute path the user selected.

    Only meaningful when SurgicalAI's backend runs locally on the user's own
    machine (the intended install target) — it requires a GUI/display session
    and Python's stdlib `tkinter`. If either is unavailable (e.g. a headless
    server), this fails clearly and the user falls back to typing the path.

    Admin-gated ONLY on hosted (Postgres) instances — workspace_path is the
    trust root for the entire file browser sandbox (see routers/files.py:_safe_path)
    there, so only admins may set it on a shared instance. A local/SQLite install
    is single-user by nature (one person, one machine, one folder), so there's
    no multi-tenant risk and any authenticated user may browse.
    """
    is_admin = getattr(request.state, "is_admin", False)
    user_id = _get_user_id(request)
    if USE_POSTGRES and not is_admin:
        raise HTTPException(status_code=403, detail="Admin access required to browse for a workspace directory")

    from services.folder_picker import NO_NATIVE_PICKER_MESSAGE, native_picker_available
    if not native_picker_available():
        raise HTTPException(status_code=501, detail=NO_NATIVE_PICKER_MESSAGE)

    result: dict = {}
    dialog_thread = threading.Thread(target=_open_directory_dialog, args=(result,), daemon=True)
    dialog_thread.start()
    dialog_thread.join(timeout=120)

    if dialog_thread.is_alive():
        # The user didn't respond in time — force-close the dialog's Tk window
        # so it doesn't linger indefinitely on the host machine. tkinter isn't
        # officially thread-safe, but destroying the root from here is the
        # only practical way to reclaim it: the dialog thread is stuck inside
        # a blocking native call and cannot check for cancellation itself.
        root = result.get("root")
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass
        _dlog("settings_browse_directory_timeout", user_id=user_id)
        raise HTTPException(status_code=504, detail="Directory picker timed out — please type the path manually")

    if "error" in result:
        _dlog("settings_browse_directory_failed", user_id=user_id, error=result["error"])
        raise HTTPException(
            status_code=500,
            detail=f"Could not open a folder picker on this machine ({str(result['error'])[:200]}). "
                   "Please type the path manually instead."
        )

    from routers.repositories import _checked_picker_path
    path = _checked_picker_path(result.get("path", ""))
    _dlog("settings_browse_directory_picked", user_id=user_id, path=path)
    return {"path": path}


@router.get("/models")
def get_available_models(request: Request):
    """Return only Claude models — SurgicalAI is optimised exclusively for Claude API."""
    user_id = _get_user_id(request)

    # SurgicalAI runs exclusively on Claude. All other model families are hidden.
    # GPT, Gemini, and Ollama models are preserved in comments for future re-enabling.

    # Verified against the live Anthropic key via /v1 probe — only IDs the
    # account actually accepts are listed (others 404 at request time).
    claude_models = CLAUDE_MODELS

    # OpenAI models — only shown when an OpenAI key is configured
    openai_models = []
    has_openai = bool(_resolve_api_key(user_id, "openai"))
    if has_openai:
        openai_models = list(OPENAI_MODELS)

    # xAI Grok models — only shown when a Grok key is configured (same
    # key-gating pattern as the OpenAI block above; Claude is ungated).
    # `provider` is "grok", NOT "openai", so the frontend mode-lock check in
    # ChatPanel.tsx (`const isGpt = m.provider === 'openai'`) does not catch
    # these — Grok intentionally gets the same access GPT has today, no new
    # restriction.
    # Pricing (docs.x.ai/developers/models, <200k prompt): grok-4.5 / 4.6 /
    # 4.7 are $2.00 input / $6.00 output per 1M tokens — same list price.
    # Cached input differs slightly (4.5 $0.30 vs 4.6/4.7 $0.50). Relative to
    # this app's cost scale: tier 2 (same as Sonnet / GPT-5.5 / Terra), well
    # below Opus premium tier 4 ($10/$50). Keep all at cost=2.
    # Do NOT list grok-4.7-fast (Cursor/Grok Build only) or hyphenated
    # grok-4-7 (rejected by xAI).
    grok_models = []
    has_grok = bool(_resolve_api_key(user_id, "grok"))
    if has_grok:
        grok_models = list(GROK_MODELS)
    _dlog("settings_models_grok_gate", user_id=user_id, has_grok=has_grok,
          grok_model_count=len(grok_models))

    # Offline mode — return ONLY Ollama models, hide cloud models entirely
    s = get_all_settings()
    toggled = s.get("ollama_enabled", "false").lower() == "true"
    # An `ollama:` model is offline too. The toggle is off then, so the cloud
    # list stays available: it is the way out.
    if toggled or s.get("architect_model", "").startswith("ollama:"):
        base_url = s.get("ollama_base_url", "http://localhost:11434")
        from services.offline.offline_client import ollama_connect_url
        call_url = ollama_connect_url(base_url)
        from services.offline.ollama_models import offline_model_choices
        from services.offline.local_only import local_model_names
        installed_names = None
        try:
            resp = httpx.get(f"{call_url}/api/tags", timeout=3)
            resp.raise_for_status()
            installed_names = local_model_names(resp.json().get("models", []))
        except Exception:
            installed_names = None
        ollama_models = offline_model_choices(installed_names)
        if installed_names is None:
            for model in ollama_models:
                model["description"] = "Ollama is not answering. Open the Ollama app on this Mac. " + model["description"]
        if not toggled:
            ollama_models = ollama_models + _with_effort(claude_models + openai_models + grok_models)
        return {
            "models": ollama_models,
            "pipeline_modes": [
                {"id": "auto", "name": "Auto", "description": "SurgicalAI natural pipeline (recommended)"},
            ]
        }

    return {
        "models": _with_effort(claude_models + openai_models + grok_models),
        "pipeline_modes": [
            {"id": "auto", "name": "Auto", "description": "SurgicalAI natural pipeline (recommended)"},
        ]
    }

@router.delete("/api-key")
def clear_api_key(request: Request):
    user_id = _get_user_id(request)
    if user_id:
        set_user_api_key(user_id, "openai", "")
        _dlog("api_key_deleted", user_id=user_id, key_type="openai")
    return {"ok": True}


@router.post("/verify-key")
def verify_key(body: dict, request: Request):
    """Test OpenAI key, then encrypt + store per-user."""
    from openai import OpenAI, AuthenticationError
    key = body.get("key", "")
    if not key:
        raise HTTPException(status_code=400, detail="No key provided")
    try:
        client = OpenAI(api_key=key)
        client.models.list()
        # Store encrypted per-user
        user_id = _get_user_id(request)
        if user_id:
            encrypted = encrypt_api_key(key)
            set_user_api_key(user_id, "openai", encrypted)
        return {"ok": True, "message": "API key verified, encrypted, and saved"}
    except AuthenticationError:
        raise HTTPException(status_code=401, detail="Invalid API key")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/verify-anthropic-key")
def verify_anthropic_key(body: dict, request: Request):
    """Test Anthropic key, then encrypt + store per-user."""
    key = body.get("key", "")
    if not key:
        raise HTTPException(status_code=400, detail="No key provided")
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=key)
        from services.usage_context import usage_probe
        with usage_probe():  # key check, not chat spend
            client.messages.create(
                model="claude-sonnet-4-6",
                max_tokens=16,
                messages=[{"role": "user", "content": "Hi"}],
            )
        # Store encrypted per-user
        user_id = _get_user_id(request)
        if user_id:
            encrypted = encrypt_api_key(key)
            set_user_api_key(user_id, "anthropic", encrypted)
        return {"ok": True, "message": "Anthropic key verified, encrypted, and saved"}
    except Exception as e:
        err_msg = str(e)
        if "authentication" in err_msg.lower() or "api key" in err_msg.lower() or "401" in err_msg:
            raise HTTPException(status_code=401, detail="Invalid Anthropic API key")
        raise HTTPException(status_code=500, detail=f"Verification failed: {err_msg}")



# gemini-status endpoint defined below after verify-gemini-key

@router.post("/verify-gemini-key")
def verify_gemini_key(body: dict, request: Request):
    """Test Google Gemini API key, encrypt + store per-user."""
    key = body.get("key", "")
    if not key:
        raise HTTPException(status_code=400, detail="No key provided")
    try:
        import httpx
        # Quick test call using OpenAI-compat endpoint
        from openai import OpenAI
        gclient = OpenAI(
            api_key=key,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        )
        gclient.models.list()
        user_id = _get_user_id(request)
        if user_id:
            encrypted = encrypt_api_key(key)
            set_user_api_key(user_id, "gemini", encrypted)
        # Per-user only — no global write
        return {"ok": True, "message": "Gemini API key verified and saved"}
    except Exception as e:
        err = str(e).lower()
        if "401" in str(e) or "invalid" in err or "api_key" in err:
            raise HTTPException(status_code=401, detail="Invalid Gemini API key")
        raise HTTPException(status_code=500, detail=f"Verification failed: {str(e)[:200]}")


@router.post("/verify-grok-key")
def verify_grok_key(body: dict, request: Request):
    """Test xAI Grok API key, encrypt + store per-user.

    Mirrors verify_gemini_key above: xAI's API is OpenAI-compatible, so the key
    is probed with the standard OpenAI SDK pointed at xAI's base_url
    (https://api.x.ai/v1) via `models.list()`. Stored under the new
    key_type="grok" value in the existing per-user `user_api_keys` table — no
    schema migration needed, since key_type is already a free-form string
    discriminator.
    """
    from services.grok_provider import GROK_BASE_URL
    key = body.get("key", "")
    if not key:
        _dlog("verify_grok_key_missing_key")
        raise HTTPException(status_code=400, detail="No key provided")
    try:
        from openai import OpenAI
        xclient = OpenAI(api_key=key, base_url=GROK_BASE_URL)
        xclient.models.list()
        user_id = _get_user_id(request)
        if user_id:
            encrypted = encrypt_api_key(key)
            set_user_api_key(user_id, "grok", encrypted)
            _dlog("verify_grok_key_stored", user_id=user_id, key_type="grok")
        else:
            _dlog("verify_grok_key_verified_unauthenticated")
        # Per-user only — no global write
        return {"ok": True, "message": "xAI Grok API key verified and saved"}
    except HTTPException:
        raise
    except Exception as e:
        err = str(e).lower()
        _dlog("verify_grok_key_failed", error_type=type(e).__name__, error=str(e)[:300])
        if "401" in str(e) or "invalid" in err or "api_key" in err or "authentication" in err:
            raise HTTPException(status_code=401, detail="Invalid xAI Grok API key")
        raise HTTPException(status_code=500, detail=f"Verification failed: {str(e)[:200]}")


@router.get("/grok-status")
def grok_status(request: Request):
    """Check if an xAI Grok API key is configured for this user.

    Returns BOTH `configured` and `connected` with the same value on purpose:
    /settings/gemini-status returns only `configured` while
    frontend/src/components/SettingsModal.tsx reads `s?.connected` from it, so
    the Gemini indicator can never light up. Returning both keys avoids
    reproducing that pre-existing mismatch for Grok.
    """
    user_id = _get_user_id(request)
    key = _resolve_api_key(user_id, "grok")
    _dlog("grok_status_checked", user_id=user_id, configured=bool(key))
    return {"configured": bool(key), "connected": bool(key)}


@router.get("/gemini-status")
def gemini_status(request: Request):
    """Check if Gemini API key is configured for this user."""
    user_id = _get_user_id(request)
    key = _resolve_api_key(user_id, "gemini")
    return {"configured": bool(key)}


_PULLS: set[str] = set()


def _local_only() -> None:
    if USE_POSTGRES:
        raise HTTPException(status_code=404, detail="Not available on hosted deployments.")


def _in_docker() -> bool:
    return os.environ.get("SURGICALAI_IN_DOCKER") == "1" or Path("/.dockerenv").is_file()


def _host_ram_gb():
    if _in_docker():
        return None
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except (ValueError, OSError, AttributeError):
        return None


def _host_free_gb():
    if _in_docker():
        return None
    try:
        return round(shutil.disk_usage(Path.home()).free / 1e9, 1)
    except OSError:
        return None


def _ollama_base(raw) -> str:
    """The saved Ollama URL. Not rewritten. Callers that open a connection use _ollama_call_base."""
    base = ((raw or get_setting("ollama_base_url", "http://localhost:11434")) or "").strip().rstrip("/")
    if not base.lower().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Ollama URL must start with http:// or https://")
    return base


def _ollama_call_base(raw) -> str:
    from services.offline.offline_client import ollama_connect_url
    return ollama_connect_url(_ollama_base(raw))


@router.get("/ollama/catalog")
def ollama_catalog(base_url: str = ""):
    _local_only()
    from services.offline.ollama_models import CATALOG, ctx_bounds, installed_tag, slow_warning
    from services.offline.local_only import is_cloud_name, is_remote_entry

    saved = _ollama_base(base_url)
    base = _ollama_call_base(base_url)
    installed, reachable = {}, False

    def _read_tags() -> bool:
        nonlocal installed, reachable
        r = httpx.get(f"{base}/api/tags", timeout=3)
        r.raise_for_status()
        reachable = True
        installed = {}
        for m in r.json().get("models", []):
            if is_remote_entry(m) or is_cloud_name(str(m.get("name", ""))):
                continue
            installed[str(m.get("name", "")).lower()] = round(m.get("size", 0) / 1e9, 1)
        return True

    try:
        _read_tags()
    except Exception:
        from services.offline.bundled_ollama import ensure_started
        if ensure_started(base):
            try:
                _read_tags()
            except Exception:
                reachable = False
    from services.offline.offline_client import OLLAMA_UNREACHABLE_DETAIL
    ram = _host_ram_gb()
    models = []
    for m in CATALOG:
        bounds = ctx_bounds(m.id, ram)
        models.append({
            "id": m.id,
            "label": m.label,
            "description": m.description,
            "uncensored": m.uncensored,
            "large": m.large,
            "min_ram_gb": m.min_ram_gb,
            "tools": m.tools,
            "size_gb": m.size_gb,
            "installed": bool(installed_tag(m, installed)),
            "warning": slow_warning(m.id, ram),
            "aliases": list(m.aliases),
            "max_ctx": m.max_ctx,
            "ctx_min": bounds[0] if bounds else 0,
            "ctx_safe_max": bounds[1] if bounds else 0,
        })
    return {
        "reachable": reachable,
        "base_url": saved,
        "detail": "" if reachable else OLLAMA_UNREACHABLE_DETAIL,
        "system_ram_gb": ram,
        "models": models,
    }


@router.post("/ollama/pull")
async def ollama_pull(body: dict):
    _local_only()
    from services.offline.ollama_models import lookup
    from services.semantic_models import pull_entry

    name = str((body or {}).get("name", ""))
    entry = lookup(name) or pull_entry(name)
    if entry is None:
        raise HTTPException(status_code=400, detail="Unknown model.")
    if entry.large:
        ram = _host_ram_gb()
        if ram is not None and ram < entry.min_ram_gb - 0.5:
            raise HTTPException(
                status_code=400,
                detail=f"{entry.label} needs a Mac with {entry.min_ram_gb} GB of memory. This Mac has {ram} GB.",
            )
        free = _host_free_gb()
        need = entry.size_gb + 5
        if free is not None and free < need:
            raise HTTPException(
                status_code=400,
                detail=f"Not enough free disk space: needs about {need:.0f} GB, has {free} GB.",
            )
    saved = _ollama_base((body or {}).get("base_url"))
    base = _ollama_call_base((body or {}).get("base_url"))
    from services.offline.local_only import refusal
    if refused := refusal(saved):
        raise HTTPException(status_code=400, detail=refused)
    if entry.id in _PULLS:
        raise HTTPException(status_code=409, detail="That model is already downloading.")
    # Start the bundled Ollama app when its server is down (the catalog route does this too).
    # Blocks up to 8 seconds, so it runs off the event loop.
    from services.offline.bundled_ollama import ensure_started
    import asyncio as _asyncio

    await _asyncio.to_thread(ensure_started, base)

    from services.offline.offline_client import ollama_version
    from services.offline.ollama_models import outdated_ollama
    if too_old := outdated_ollama(entry.id, await _asyncio.to_thread(ollama_version, base)):
        raise HTTPException(status_code=400, detail=too_old)

    async def relay():
        _PULLS.add(entry.id)
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(None, connect=10)) as c:
                async with c.stream(
                    "POST",
                    f"{base}/api/pull",
                    json={"model": entry.id, "stream": True},
                ) as r:
                    if r.status_code != 200:
                        text = (await r.aread()).decode("utf-8", "replace")[:300]
                        yield json.dumps({"error": f"Ollama returned {r.status_code}: {text}"}) + "\n"
                        return
                    async for line in r.aiter_lines():
                        if line:
                            yield line + "\n"
        except Exception as exc:
            yield json.dumps({"error": f"Could not reach Ollama at {saved}: {exc}"}) + "\n"
        finally:
            _PULLS.discard(entry.id)

    return StreamingResponse(
        relay(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/semantic")
def semantic_status(request: Request):
    """Read-only. Never starts Ollama: the UI polls this every 3 seconds while indexing,
    and ensure_started() can block for 8 seconds and runs `open -a`."""
    _local_only()
    from services import semantic_index as sx
    from services.semantic_models import is_installed

    base = _ollama_call_base(None)
    reachable, installed = False, False
    try:
        tags = httpx.get(f"{base}/api/tags", timeout=2).json().get("models", [])
        reachable = True
        installed = is_installed(sx.model_id().id, [m.get("name", "") for m in tags])
    except Exception:
        pass
    m = sx.model_id()
    return {"enabled": sx.enabled(), "model": m.id, "label": m.label, "size_gb": m.size_gb,
            "ollama_reachable": reachable, "installed": installed,
            "repos": sx.status_for_user(_get_user_id(request))}


@router.post("/semantic")
def semantic_set(body: dict, request: Request):
    _local_only()
    from services import semantic_index as sx
    from services.offline.bundled_ollama import ensure_started

    enabled = bool((body or {}).get("enabled"))
    set_setting("semantic_search_enabled", "true" if enabled else "false")
    _dlog("semantic_search_toggled", user_id=_get_user_id(request), enabled=enabled)
    if enabled:
        ensure_started(_ollama_call_base(None))   # once, on the user's click
        sx.start_for_user(_get_user_id(request))
    return semantic_status(request)


@router.post("/test-ollama")
def test_ollama(body: dict = None):
    """Test Ollama connectivity."""
    saved = (body or {}).get("base_url") or get_setting("ollama_base_url", "http://localhost:11434")
    from services.offline.offline_client import ollama_connect_url
    base_url = ollama_connect_url(saved)
    try:
        resp = httpx.get(f"{base_url}/api/tags", timeout=5)
        resp.raise_for_status()
        models = [m["name"] for m in resp.json().get("models", [])]
        return {"ok": True, "models": models, "message": f"Connected to Ollama at {saved}"}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Cannot connect to Ollama: {str(e)}")
