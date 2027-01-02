import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from auth_test_utils import fake_request
from routers import settings as settings_router
from services.offline import offline_client
from services.offline.offline_client import ollama_connect_url, resolve_ollama_base_url
from services.offline.ollama_models import CATALOG, lookup, offline_model_choices, tools_supported


def test_resolve_ollama_base_url_rewrites_loopback_only_inside_docker():
    assert resolve_ollama_base_url("http://localhost:11434", inside_docker=True) == "http://host.docker.internal:11434"
    assert resolve_ollama_base_url("http://127.0.0.1:11434/", inside_docker=True) == "http://host.docker.internal:11434"
    assert resolve_ollama_base_url("http://[::1]:11434", inside_docker=True) == "http://host.docker.internal:11434"
    assert resolve_ollama_base_url("http://192.168.1.9:11434", inside_docker=True) == "http://192.168.1.9:11434"
    assert resolve_ollama_base_url("http://127.0.0.1:11434", inside_docker=False) == "http://127.0.0.1:11434"


def test_connect_url_pins_docker_host_to_ipv4(monkeypatch):
    monkeypatch.setattr(offline_client, "_ipv4_for", lambda host: "192.0.2.10")
    assert ollama_connect_url("http://127.0.0.1:11434", inside_docker=True) == "http://192.0.2.10:11434"
    monkeypatch.setattr(offline_client, "_ipv4_for", lambda host: None)
    assert ollama_connect_url("http://localhost:11434", inside_docker=True) == "http://host.docker.internal:11434"
    assert ollama_connect_url("http://127.0.0.1:11434", inside_docker=False) == "http://127.0.0.1:11434"


def test_offline_picker_lists_catalog_when_nothing_is_installed():
    choices = offline_model_choices([])
    ids = [m["id"] for m in choices]
    assert "ollama:qwen2.5-coder:7b" in ids
    assert "ollama:qwen3.8:27b" not in ids
    assert any(not m["installed"] for m in choices)
    assert len(choices) >= 2


def test_large_model_shown_only_when_installed():
    hidden = offline_model_choices([])
    assert "ollama:qwen3.8:27b" not in [m["id"] for m in hidden]
    shown = offline_model_choices(["qwen3.8:27b"])
    assert any(m["id"] == "ollama:qwen3.8:27b" and m["installed"] for m in shown)


def test_tools_supported_only_for_large_catalog_entry():
    assert tools_supported("qwen3.8:27b") is True
    assert tools_supported("ollama:qwen3.8:27b") is True
    assert tools_supported("qwen2.5-coder:7b") is False
    assert tools_supported("hf.co/RootMonsteR/Qwen3-14B-Abliterated-GGUF:Q5_K_M") is False
    assert lookup("qwen3.8:27b") is not None
    assert lookup("qwen3.8:27b").supports_think is True
    # Only the large models get the full tool set.
    assert [m.id for m in CATALOG if m.tools] == [
        "qwen3.8:27b", "qwen4:35b-a3b-q4_K_M", "muse-glimmer-1.5:30b-q4_K"]
    assert lookup("qwen3-coder:30b") is None


def test_model_supports_think_matches_the_old_name_rule_for_shipped_models():
    from services.offline.ollama_models import model_supports_think

    for name in (
        "qwen3.8:27b",
        "ollama:qwen3.8:27b",
        "hf.co/RootMonsteR/Qwen3-14B-Abliterated-GGUF:Q5_K_M",
        "qwen3:custom-local",
    ):
        assert model_supports_think(name) == ("qwen3" in name.lower())
    assert model_supports_think("qwen2.5-coder:7b") is False


def test_offline_picker_marks_installed_and_keeps_extra_local_models():
    choices = offline_model_choices(["qwen2.5-coder:7b", "llama3.2:3b"])
    by_id = {m["id"]: m for m in choices}
    assert by_id["ollama:qwen2.5-coder:7b"]["installed"] is True
    assert by_id["ollama:llama3.2:3b"]["installed"] is True
    assert by_id["ollama:hf.co/RootMonsteR/Qwen3-14B-Abliterated-GGUF:Q5_K_M"]["installed"] is False


def test_lookup_known_and_unknown():
    assert lookup("qwen2.5-coder:7b") is not None
    assert lookup("QWEN2.5-CODER:7B") is not None
    assert lookup("not-in-catalog") is None


def test_ollama_catalog_installed_and_unreachable(monkeypatch):
    monkeypatch.setattr(settings_router, "USE_POSTGRES", False)

    class TagsResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"models": [{"name": "qwen2.5-coder:7b", "size": 4_700_000_000}]}

    monkeypatch.setattr(settings_router.httpx, "get", lambda url, timeout=3: TagsResp())

    monkeypatch.setattr(settings_router, "_host_ram_gb", lambda: 32.0)
    out = settings_router.ollama_catalog("http://127.0.0.1:11434")
    assert out["reachable"] is True
    assert out["base_url"] == "http://127.0.0.1:11434"
    assert out["detail"] == ""
    assert out["system_ram_gb"] == 32.0
    by_id = {m["id"]: m for m in out["models"]}
    assert by_id["qwen2.5-coder:7b"]["installed"] is True
    assert by_id["hf.co/RootMonsteR/Qwen3-14B-Abliterated-GGUF:Q5_K_M"]["installed"] is False
    large = by_id["qwen3.8:27b"]
    assert large["large"] is True
    assert large["min_ram_gb"] == 32
    assert large["tools"] is True
    assert large["max_ctx"] == 0
    assert large["ctx_min"] == 0
    muse = by_id["muse-glimmer-1.5:30b-q4_K"]
    assert muse["max_ctx"] == 1_048_576
    assert muse["ctx_min"] == 32768
    assert muse["ctx_safe_max"] == 65536

    def fail_get(url, timeout=3):
        raise httpx.ConnectError("nope", request=httpx.Request("GET", url))

    monkeypatch.setattr(settings_router.httpx, "get", fail_get)
    out2 = settings_router.ollama_catalog("http://127.0.0.1:11434")
    assert out2["reachable"] is False
    assert out2["base_url"] == "http://127.0.0.1:11434"
    assert "Open the Ollama app" in out2["detail"]
    assert "host.docker.internal" not in out2["detail"]


def test_ollama_pull_large_ram_and_disk_guards(monkeypatch):
    monkeypatch.setattr(settings_router, "USE_POSTGRES", False)
    monkeypatch.setattr(settings_router, "_host_ram_gb", lambda: 16.0)
    monkeypatch.setattr(settings_router, "_host_free_gb", lambda: 100.0)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(settings_router.ollama_pull({"name": "qwen3.8:27b"}))
    assert exc.value.status_code == 400
    assert "32 GB" in exc.value.detail

    monkeypatch.setattr(settings_router, "_host_ram_gb", lambda: 32.0)
    monkeypatch.setattr(settings_router, "_host_free_gb", lambda: 10.0)
    with pytest.raises(HTTPException) as exc2:
        asyncio.run(settings_router.ollama_pull({"name": "qwen3.8:27b"}))
    assert exc2.value.status_code == 400
    assert "disk" in exc2.value.detail.lower()


def test_ollama_pull_unknown_400(monkeypatch):
    monkeypatch.setattr(settings_router, "USE_POSTGRES", False)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(settings_router.ollama_pull({"name": "evil-model"}))
    assert exc.value.status_code == 400


def test_ollama_pull_hosted_404(monkeypatch):
    monkeypatch.setattr(settings_router, "USE_POSTGRES", True)
    with pytest.raises(HTTPException) as exc:
        settings_router.ollama_catalog("")
    assert exc.value.status_code == 404


def test_ollama_pull_duplicate_409(monkeypatch):
    monkeypatch.setattr(settings_router, "USE_POSTGRES", False)
    settings_router._PULLS.add("qwen2.5-coder:7b")
    try:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                settings_router.ollama_pull(
                    {"name": "qwen2.5-coder:7b", "base_url": "http://127.0.0.1:11434"}
                )
            )
        assert exc.value.status_code == 409
    finally:
        settings_router._PULLS.discard("qwen2.5-coder:7b")


@pytest.mark.ollama_down
def test_ollama_pull_relay_and_error_line(monkeypatch):
    monkeypatch.setattr(settings_router, "USE_POSTGRES", False)
    settings_router._PULLS.clear()

    lines = [
        json.dumps({"status": "pulling manifest"}),
        json.dumps({"status": "success"}),
    ]

    class FakeStream:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def aiter_lines(self):
            for ln in lines:
                yield ln

        async def aread(self):
            return b""

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        def stream(self, method, url, json=None):
            return FakeStream()

    monkeypatch.setattr(settings_router.httpx, "AsyncClient", lambda **k: FakeClient())
    # The route now starts the bundled app first; without this it would probe a real Ollama.
    import services.offline.bundled_ollama as _bo
    monkeypatch.setattr(_bo, "ensure_started", lambda base, **k: True)

    async def _run():
        resp = await settings_router.ollama_pull(
            {"name": "qwen2.5-coder:7b", "base_url": "http://127.0.0.1:11434"}
        )
        chunks = []
        async for part in resp.body_iterator:
            chunks.append(part)
        return "".join(
            c.decode() if isinstance(c, (bytes, bytearray)) else c for c in chunks
        )

    text = asyncio.run(_run())
    assert "pulling manifest" in text
    assert "success" in text
    assert "qwen2.5-coder:7b" not in settings_router._PULLS


def test_qwen4_matches_qwen38_and_no_model_was_removed():
    from services.offline.ollama_models import (
        history_tool_supported, model_supports_think, sampling_options,
    )

    tag = "qwen4:35b-a3b-q4_K_M"
    assert [m.id for m in CATALOG][:4] == [
        "qwen2.5-coder:7b",
        "hf.co/RootMonsteR/Qwen3-14B-Abliterated-GGUF:Q5_K_M",
        "qwen3.8:27b",
        tag,
    ]
    for name in (tag, f"ollama:{tag}"):
        assert tools_supported(name) and history_tool_supported(name)
        assert model_supports_think(name)
        assert sampling_options(name) == sampling_options("qwen3.8:27b")
    assert not tools_supported("qwen4:35b-a3b")
    assert f"ollama:{tag}" not in [m["id"] for m in offline_model_choices([])]
    assert f"ollama:{tag}" in [m["id"] for m in offline_model_choices([tag])]


@pytest.mark.parametrize("tag,label", [
    ("qwen3.8:27b", "Qwen3.8 27B"), ("qwen4:35b-a3b-q4_K_M", "Qwen4 35B-A3B"),
])
def test_low_memory_error_names_the_model(monkeypatch, tag, label):
    monkeypatch.setattr(settings_router, "_local_only", lambda: None)
    monkeypatch.setattr(settings_router, "_host_ram_gb", lambda: 16)
    with pytest.raises(HTTPException) as err:
        asyncio.run(settings_router.ollama_pull({"name": tag}))
    assert err.value.detail == f"{label} needs a Mac with 32 GB of memory. This Mac has 16 GB."


def test_muse_tag_aliases_are_the_same_model():
    for tag in ("muse-glimmer-1.5:30b-q4_K", "muse-glimmer-1.5:30b", "muse-glimmer-1.5:latest"):
        assert tools_supported(tag) and tools_supported(f"ollama:{tag}")


def test_muse_downloaded_under_an_alias_is_offered_under_that_tag():
    from services.offline.ollama_models import offline_model_choices

    rows = offline_model_choices(["muse-glimmer-1.5:latest"])
    muse = [r for r in rows if "muse" in r["id"]]
    assert [(r["id"], r["installed"]) for r in muse] == [("ollama:muse-glimmer-1.5:latest", True)]


@pytest.mark.parametrize("version,ok", [
    ("0.40.26", True), ("0.41.0", True), ("0.40.25", False), ("0.40.21", False), ("", True), ("0.0.0", True),
])
def test_muse_needs_a_recent_ollama(version, ok):
    from services.offline.ollama_models import outdated_ollama

    assert (outdated_ollama("muse-glimmer-1.5:30b-q4_K", version) == "") is ok


def test_qwen4_warns_below_48_gb():
    from services.offline.ollama_models import slow_warning

    assert "very slow" in slow_warning("qwen4:35b-a3b-q4_K_M", 32.0)
    assert slow_warning("qwen4:35b-a3b-q4_K_M", 64.0) == ""
    assert slow_warning("qwen3.8:27b", 32.0) == ""


@pytest.mark.parametrize("ram,safe", [
    (16.0, 65536),
    (32.0, 65536),
    (32.5, 65536),
    (48.0, 262144),
    (64.0, 524288),
    (128.0, 1_048_576),
    (None, 1_048_576),
])
def test_muse_ctx_bounds_follow_the_ram_ladder(ram, safe):
    from services.offline.ollama_models import ctx_bounds

    assert ctx_bounds("muse-glimmer-1.5:30b-q4_K", ram) == (32768, safe, 1_048_576)
    assert ctx_bounds("muse-glimmer-1.5:latest", ram) == (32768, safe, 1_048_576)
    assert ctx_bounds("qwen3.8:27b", ram) is None
    assert ctx_bounds("qwen2.5-coder:7b", ram) is None


@pytest.fixture
def settings_db(tmp_path, monkeypatch):
    import database

    monkeypatch.setenv("SURGICALAI_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(database, "USE_POSTGRES", False)
    monkeypatch.setattr(database, "DB_DIR", tmp_path)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "surgicalai.db")
    database.init_db()
    return tmp_path


def _save_ctx(monkeypatch, tokens, *, confirmed=None, ram=48.0, **fields):
    from auth_test_utils import fake_request
    from models.schemas import SettingsUpdate

    monkeypatch.setattr(settings_router, "_host_ram_gb", lambda: ram)
    payload = {
        "ollama_model": "muse-glimmer-1.5:30b-q4_K",
        "offline_context_window": tokens,
        **fields,
    }
    if confirmed is not None:
        payload["offline_context_window_confirmed"] = confirmed
    return settings_router.update_settings(SettingsUpdate(**payload), fake_request("pat"))


def _saved_ctx():
    from auth_test_utils import fake_request

    return settings_router.get_settings(fake_request("pat")).offline_context_window


def test_muse_context_save_rejects_out_of_range(settings_db, monkeypatch):
    with pytest.raises(HTTPException) as too_small:
        _save_ctx(monkeypatch, 8192)
    assert too_small.value.status_code == 422
    assert "32,768" in too_small.value.detail
    with pytest.raises(HTTPException) as too_big:
        _save_ctx(monkeypatch, 2_000_000)
    assert too_big.value.status_code == 422
    assert "1,048,576" in too_big.value.detail
    assert _saved_ctx() == 0


def test_muse_context_above_comfort_cap_needs_confirmation(settings_db, monkeypatch):
    with pytest.raises(HTTPException) as missing:
        _save_ctx(monkeypatch, 524288)
    assert missing.value.status_code == 422
    assert "Confirm" in missing.value.detail
    assert _saved_ctx() == 0

    _save_ctx(monkeypatch, 524288, confirmed=True)
    assert _saved_ctx() == 524288
    # Resending the saved value must not fail a save of something else.
    _save_ctx(monkeypatch, 524288, ollama_keep_alive="10m")
    assert _saved_ctx() == 524288


def test_muse_context_within_comfort_cap_saves_and_resets(settings_db, monkeypatch):
    _save_ctx(monkeypatch, 131072)
    assert _saved_ctx() == 131072
    _save_ctx(monkeypatch, 0)
    assert _saved_ctx() == 0


def test_context_window_is_not_saved_for_a_model_without_a_ceiling(settings_db, monkeypatch):
    _save_ctx(monkeypatch, 524288, ollama_model="qwen3.8:27b")
    assert _saved_ctx() == 0


def test_hosted_save_ignores_the_context_window(settings_db, monkeypatch):
    monkeypatch.setattr(settings_router, "USE_POSTGRES", True)
    result = _save_ctx(monkeypatch, 131072)
    assert result["ok"] is True
    assert "offline_context_window" not in result["updated"]
    assert _saved_ctx() == 0
