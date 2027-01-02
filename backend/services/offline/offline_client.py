"""
Offline model client — talks to Ollama directly (Qwen2.5-Coder:7b by default).

Every mitigation here is evidence-based (see OFFLINE_MODE.md for sources):
  1. num_ctx is ALWAYS set explicitly. Ollama's default (2048) silently
     truncates the start of the messages array (i.e. the system prompt) when
     context overflows, which looks like "the model ignores instructions" but
     is actually silent context starvation. (Aider-AI/aider#2371)
  2. num_predict is sized to the task (file length) since Ollama has no
     "stop on sentence boundary" — it hard-cuts mid-token at the limit.
     (ollama/ollama#4230, maintainer-confirmed expected behavior)
  3. keep_alive is set long (30m) so the model isn't unloaded between
     requests, avoiding a slow cold-start reload on every message.
  4. A hard client-side timeout + single retry-with-backoff, because Ollama
     itself has no request timeout and can hang indefinitely under memory
     pressure (StackOverflow #79040747: 67-minute hang; continuedev/continue#10124: 500s).
  5. Output is defensively stripped of leaked chat-template tokens
     (e.g. <|im_start|>, <|im_end|>) that quantized builds sometimes echo.
"""
from __future__ import annotations

import re
import socket
import time
from pathlib import Path
from typing import AsyncIterator, Optional
from urllib.parse import urlsplit, urlunsplit

import httpx

from database import get_setting
from services.semantic_models import is_embed_name
from . import local_only
from .ollama_models import (
    always_samples,
    bare_model_name,
    catalog_num_ctx,
    ctx_bounds,
    host_ram_gb,
    lookup,
    model_supports_think,
    outdated_ollama,
    sampling_options,
    think_level,
)

# Conservative defaults — override via Settings.
DEFAULT_MODEL = "qwen2.5-coder:7b"
DEFAULT_BASE_URL = "http://localhost:11434"
DEFAULT_NUM_CTX = 16384          # explicit — never rely on Ollama's 2048 default
DEFAULT_KEEP_ALIVE = "30m"
CONNECT_TIMEOUT_S = 10
REQUEST_TIMEOUT_S = 180          # hard ceiling; Ollama has no server-side timeout
LARGE_REQUEST_TIMEOUT_S = 600
MAX_RETRIES = 1                  # one retry on hang/timeout, then surface an error

# Leaked chat-template / instruction-echo artifacts seen in quantized builds.
_TEMPLATE_LEAK_RE = re.compile(
    r"<\|im_start\|>.*?<\|im_end\|>|<\|im_start\|>|<\|im_end\|>|###<\|.*?\|>",
    re.DOTALL,
)


class OfflineModelError(Exception):
    """Raised when the local model fails or hangs after retries."""


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}

OLLAMA_UNREACHABLE_DETAIL = (
    "Ollama is not answering. Open the Ollama app on this Mac. Stay on the SurgicalAI page. "
    "If the Ollama app is open and this still fails, quit it and start it with "
    "OLLAMA_HOST=0.0.0.0:11434 so Docker can reach it."
)


def resolve_ollama_base_url(raw: Optional[str], *, inside_docker: Optional[bool] = None) -> str:
    """Return the URL to call. Inside Docker, a loopback host is reached as
    host.docker.internal for this request only. The saved setting is not changed.
    """
    base = (raw or DEFAULT_BASE_URL).strip().rstrip("/")
    docker = Path("/.dockerenv").is_file() if inside_docker is None else inside_docker
    if not docker or not base.lower().startswith(("http://", "https://")):
        return base
    parts = urlsplit(base)
    host = (parts.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return base
    port = f":{parts.port}" if parts.port else ""
    user = ""
    if parts.username:
        user = parts.username
        if parts.password:
            user += f":{parts.password}"
        user += "@"
    rewritten = urlunsplit((
        parts.scheme,
        f"{user}host.docker.internal{port}",
        parts.path,
        parts.query,
        parts.fragment,
    ))
    return rewritten.rstrip("/")


def _ipv4_for(host: str) -> Optional[str]:
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
    except socket.gaierror:
        return None
    for info in infos:
        addr = info[4][0]
        if addr:
            return addr
    return None


def ollama_connect_url(raw: Optional[str], *, inside_docker: Optional[bool] = None) -> str:
    """URL used for the HTTP call. Inside Docker, host.docker.internal is pinned
    to IPv4. That name also has an IPv6 address this machine cannot route, and a
    failed v6 attempt is reported as 'network unreachable' even when IPv4 works.
    """
    base = resolve_ollama_base_url(raw, inside_docker=inside_docker)
    parts = urlsplit(base)
    if (parts.hostname or "").lower() != "host.docker.internal":
        return base
    ip = _ipv4_for("host.docker.internal")
    if not ip:
        return base
    port = f":{parts.port}" if parts.port else ""
    user = ""
    if parts.username:
        user = parts.username
        if parts.password:
            user += f":{parts.password}"
        user += "@"
    return urlunsplit((parts.scheme, f"{user}{ip}{port}", parts.path, parts.query, parts.fragment)).rstrip("/")


def resolve_offline_model() -> str:
    """The model the picker chose, else the ollama_model setting."""
    picked = (get_setting("architect_model", "") or "").strip()
    if picked.startswith("ollama:"):
        name = picked[len("ollama:"):].strip()
        if name:
            return name
    return get_setting("ollama_model", DEFAULT_MODEL)


def get_offline_config() -> dict:
    return {
        "base_url": ollama_connect_url(get_setting("ollama_base_url", DEFAULT_BASE_URL)),
        "model": resolve_offline_model(),
        "num_ctx": int(get_setting("ollama_num_ctx", str(DEFAULT_NUM_CTX)) or DEFAULT_NUM_CTX),
    }


# 64K context is the most a Mac with 32 GB or less holds without heavy swapping.
_SMALL_RAM_GB = 32.5
_SMALL_RAM_MAX_CTX = 65536
_THINKING_REPLY_ROOM = 2048


def offline_think_level(model: str, *, background: bool = False):
    """The Thinking setting applied to this model. None: it has no levels."""
    return think_level(model, get_setting("offline_thinking", ""), background=background)


def is_thinking(level) -> bool:
    return level not in (None, "off")


def _request_extras(model: str, background: bool) -> dict:
    level = offline_think_level(model, background=background)
    if level is not None:
        return {"think": False if level == "off" else level}
    return {"think": False} if model_supports_think(model) else {}


def effective_num_ctx(model: str) -> int:
    """Catalog context when the user has not changed ollama_num_ctx, else the setting."""
    setting = int(get_setting("ollama_num_ctx", str(DEFAULT_NUM_CTX)) or DEFAULT_NUM_CTX)
    pinned = catalog_num_ctx(model)
    ctx = pinned if pinned and setting == DEFAULT_NUM_CTX else setting
    ram = host_ram_gb()
    # The Settings picker has its own key so a large window chosen for one
    # model never reaches a model without a documented ceiling.
    bounds = ctx_bounds(model, ram)
    picked = _picked_context_window() if bounds else 0
    if picked:
        lo, _safe, hard = bounds
        return max(lo, min(picked, hard))
    if ram is not None and ram <= _SMALL_RAM_GB:
        return min(ctx, _SMALL_RAM_MAX_CTX)
    return ctx


def _picked_context_window() -> int:
    """Tokens chosen in Settings, or 0 for the default."""
    try:
        return max(0, int(get_setting("offline_context_window", "0") or 0))
    except (TypeError, ValueError):
        return 0


def require_local(model: str, *, ask_server: bool = False) -> None:
    """Raise before anything is sent to a server or cloud model off this machine."""
    raw = get_setting("ollama_base_url", DEFAULT_BASE_URL)
    reason = local_only.refusal(
        raw, model, call_url=ollama_connect_url(raw), ask_server=ask_server)
    if reason:
        raise OfflineModelError(reason)


def require_recent_ollama(model: str) -> None:
    """Stop early with a clear message when this Ollama is too old for the model."""
    if not lookup(bare_model_name(model)):
        return
    base = ollama_connect_url(get_setting("ollama_base_url", DEFAULT_BASE_URL))
    reason = outdated_ollama(model, ollama_version(base))
    if reason:
        raise OfflineModelError(reason)


def ollama_version(base_url: str) -> str:
    try:
        with httpx.Client(timeout=5, trust_env=False) as client:
            r = client.get(f"{base_url.rstrip('/')}/api/version")
            r.raise_for_status()
            return str(r.json().get("version") or "")
    except Exception:
        return ""  # not answering: the chat call reports that itself


_LARGE_BYTES = 15_000_000_000


def unload_other_large_models(model: str) -> list:
    """Two large models do not fit a 32 GB Mac. Unload any other before this one loads."""
    mine = lookup(bare_model_name(model))
    if not mine or not mine.large:
        return []
    base = ollama_connect_url(get_setting("ollama_base_url", DEFAULT_BASE_URL))
    unloaded = []
    try:
        with httpx.Client(timeout=10, trust_env=False) as client:
            running = client.get(f"{base}/api/ps").json().get("models", [])
            for row in running:
                name = str(row.get("name", ""))
                other = lookup(name)
                if not name or other is mine or is_embed_name(name):
                    continue
                if not (other and other.large) and int(row.get("size") or 0) < _LARGE_BYTES:
                    continue
                client.post(f"{base}/api/generate", json={"model": name, "keep_alive": 0})
                unloaded.append(name)
    except Exception:
        pass  # memory hygiene only: the chat call still runs
    return unloaded


def ollama_request_options(
    model: str, options: Optional[dict] = None, *, background: bool = False,
) -> dict:
    """num_ctx always. ``think`` only for models that accept it.

    Every /api/chat payload is built with this, so it also refuses remote targets.
    """
    require_local(model)
    ctx = effective_num_ctx(model)
    return {
        "options": {**(options or {}), "num_ctx": ctx},
        **_request_extras(model, background),
    }


_TRUNC_NOTE = "\n... [truncated to fit context]"
# Rough context cost of one attached image, in characters (about 1,500 tokens).
_IMAGE_CHARS = 6000
_SYSTEM_FLOOR_CHARS = 4000
_TOOL_RESULT_FLOOR_CHARS = 1200


def message_chars(m: dict) -> int:
    """Characters one message counts for against the context budget."""
    calls = m.get("tool_calls")
    return (
        len(str(m.get("content") or ""))
        + len(str(m.get("thinking") or ""))
        + (len(str(calls)) if calls else 0)
        + _IMAGE_CHARS * len(m.get("images") or [])
    )


def protect_system_prompt(messages: list, num_ctx: int, *, reserve_chars: int = 0) -> list:
    """Keep the opening instructions when a request would overflow num_ctx.

    On overflow the Ollama runner drops tokens from the front of the prompt,
    which cuts the system instructions. Trim in this order, only while over
    budget, and stop as soon as it fits:

    1. Drop the oldest whole turns before the current user message. A turn
       runs up to the next user message, so a tool call is never separated
       from its result.
    2. Shorten tool results from the current turn, oldest first.
    3. Cut the tail of the system prompt (attached files, memory) and the
       newest tool result, never below a floor that keeps the instructions.

    ``reserve_chars`` is room taken by something outside the messages (tool schemas).

    The current user message (the request) is never changed. Returns copies;
    the caller's list is not mutated.
    """
    if not messages:
        return messages
    ctx = int(num_ctx or 0)
    msgs = [dict(m) for m in messages]
    if ctx <= 0:
        return msgs
    budget = max(512, int(ctx * 4 * 0.75) - max(0, reserve_chars))

    def total() -> int:
        return sum(message_chars(m) for m in msgs)

    if total() <= budget:
        return msgs

    has_system = msgs[0].get("role") == "system"
    def is_request(m: dict) -> bool:
        # Notes and images this app adds use the user role but are not the request.
        return m.get("role") == "user" and not m.get("injected")

    anchor = max(
        (i for i, m in enumerate(msgs) if is_request(m)),
        default=len(msgs) - 1,
    )

    start = 1 if has_system else 0
    while total() > budget and start < anchor:
        end = start + 1
        while end < anchor and not is_request(msgs[end]):
            end += 1
        del msgs[start:end]
        anchor -= end - start

    # Earlier reasoning and images go before any result of this turn is cut.
    for i in range(len(msgs) - 2):
        if total() <= budget:
            return msgs
        msgs[i].pop("thinking", None)
    for i in [n for n, m in enumerate(msgs) if m.get("images") and n != anchor][:-1]:
        if total() <= budget:
            return msgs
        msgs[i].pop("images", None)
        msgs[i]["content"] = f"{msgs[i].get('content') or ''}\n[Image removed to fit context.]"

    tool_idx = [i for i in range(anchor + 1, len(msgs)) if msgs[i].get("role") == "tool"]
    for i in tool_idx[:-1]:
        if total() <= budget:
            break
        content = str(msgs[i].get("content") or "")
        if len(content) > _TOOL_RESULT_FLOOR_CHARS:
            msgs[i]["content"] = content[:_TOOL_RESULT_FLOOR_CHARS] + _TRUNC_NOTE

    overflow = total() - budget
    if overflow <= 0:
        return msgs
    cuttable = ([0] if has_system else []) + tool_idx[-1:]
    for i in sorted(cuttable, key=lambda n: message_chars(msgs[n]), reverse=True):
        if overflow <= 0:
            break
        content = str(msgs[i].get("content") or "")
        floor = _SYSTEM_FLOOR_CHARS if i == 0 and has_system else _TOOL_RESULT_FLOOR_CHARS
        cut = min(overflow, max(0, len(content) - floor))
        if cut <= 0:
            continue
        msgs[i]["content"] = content[: len(content) - cut] + _TRUNC_NOTE
        overflow -= cut
    return msgs


_THINK_BLOCK_RE = re.compile(r"<think>.*?<\/think>\s*", re.DOTALL)
_THINK_OPEN_TAIL_RE = re.compile(r"<think>.*$", re.DOTALL)


_THINK_CLOSE_RE = re.compile(r"</think>\s*")


def _strip_think(text: str) -> str:
    text = _THINK_BLOCK_RE.sub("", text or "")
    text = _THINK_OPEN_TAIL_RE.sub("", text)
    return _THINK_CLOSE_RE.sub("", text)


class ThinkStripper:
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self._buf = ""
        self._inside = False

    def _partial(self, tag: str) -> int:
        for n in range(min(len(tag) - 1, len(self._buf)), 0, -1):
            if tag.startswith(self._buf[-n:]):
                return n
        return 0

    def feed(self, delta: str) -> str:
        self._buf += delta or ""
        out = []
        while True:
            if self._inside:
                i = self._buf.find(self.CLOSE)
                if i == -1:
                    keep = self._partial(self.CLOSE)
                    self._buf = self._buf[len(self._buf) - keep:] if keep else ""
                    break
                self._buf = self._buf[i + len(self.CLOSE):].lstrip("\n")
                self._inside = False
            else:
                i_open = self._buf.find(self.OPEN)
                i_close = self._buf.find(self.CLOSE)
                if i_close != -1 and (i_open == -1 or i_close < i_open):
                    out.append(self._buf[:i_close])
                    self._buf = self._buf[i_close + len(self.CLOSE):].lstrip("\n")
                    continue
                if i_open == -1:
                    keep = max(self._partial(self.OPEN), self._partial(self.CLOSE))
                    emit = self._buf[: len(self._buf) - keep] if keep else self._buf
                    out.append(emit)
                    self._buf = self._buf[len(emit):]
                    break
                out.append(self._buf[:i_open])
                self._buf = self._buf[i_open + len(self.OPEN):]
                self._inside = True
        return "".join(out)

    def flush(self) -> str:
        rest = "" if self._inside else self._buf
        self._buf = ""
        return rest


def is_offline_mode_enabled() -> bool:
    return get_setting("ollama_enabled", "false") == "true"


def _strip_template_leaks(text: str) -> str:
    """Defensively remove leaked chat-template tokens from model output."""
    if not text:
        return text
    return _TEMPLATE_LEAK_RE.sub("", text).strip()


def _size_aware_num_predict(input_chars: int) -> int:
    """
    Size num_predict to the task so a whole-file rewrite isn't hard-truncated
    mid-file. Roughly 1 token ~= 4 chars; rewritten output is usually similar
    size to input plus some headroom for explanation text.
    """
    est_tokens = max(512, (input_chars // 3))
    return min(est_tokens + 1024, 8192)


def request_timeout_s(model: str) -> int:
    """Seconds to wait for output. Large models load and read slowly."""
    entry = lookup(bare_model_name(model))
    return LARGE_REQUEST_TIMEOUT_S if entry and entry.large else REQUEST_TIMEOUT_S


def _background_options(model: str, temperature: float, num_predict: int) -> dict:
    """Rewrite, plain chat and summary calls keep temperature-only sampling:
    the catalog recipe has a presence penalty that would hurt code fidelity.
    A model that always thinks uses its own values and gets room to think."""
    opts = {"temperature": temperature, "num_predict": num_predict}
    if always_samples(model):
        opts.update(sampling_options(model))
        opts["num_predict"] = num_predict + _THINKING_REPLY_ROOM
    return opts


async def ollama_chat_once(
    messages: list,
    *,
    input_chars_for_sizing: int = 2000,
    num_predict: Optional[int] = None,
    temperature: float = 0.2,
) -> dict:
    """
    Non-streaming call. Returns {"content": str, "truncated": bool, "error": None}
    or raises OfflineModelError after retries are exhausted.
    """
    cfg = get_offline_config()
    opts = _background_options(
        cfg["model"], temperature,
        num_predict or _size_aware_num_predict(input_chars_for_sizing))
    safe = protect_system_prompt(messages, effective_num_ctx(cfg["model"]))

    payload = {
        "model": cfg["model"],
        "messages": safe,
        "stream": False,
        "keep_alive": DEFAULT_KEEP_ALIVE,
        **ollama_request_options(cfg["model"], opts, background=True),
    }

    last_err = None
    for attempt in range(MAX_RETRIES + 1):
        t0 = time.time()
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(request_timeout_s(cfg["model"]), connect=CONNECT_TIMEOUT_S)
            ) as client:
                resp = await client.post(f"{cfg['base_url']}/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()
                raw = (data.get("message") or {}).get("content", "")
                done_reason = data.get("done_reason", "stop")
                content = _strip_template_leaks(_strip_think(raw))
                return {
                    "content": content,
                    "truncated": done_reason == "length",
                    "duration_s": round(time.time() - t0, 1),
                    "error": None,
                }
        except (httpx.TimeoutException, httpx.ConnectError) as e:
            last_err = e
            continue
        except httpx.HTTPStatusError as e:
            # 500s from Ollama are often "not enough memory to load the model"
            # (continuedev/continue#10124) — not worth retrying.
            raise OfflineModelError(
                f"Ollama returned {e.response.status_code}: {e.response.text[:300]}. "
                "This usually means there isn't enough memory to load the model, "
                "or the model isn't pulled yet (`ollama pull qwen2.5-coder:7b`)."
            ) from e

    raise OfflineModelError(
        f"Ollama did not respond within {REQUEST_TIMEOUT_S}s after {MAX_RETRIES + 1} attempt(s) "
        f"at {cfg['base_url']}. Local models can hang under memory pressure — "
        "check `ollama ps` and available RAM/VRAM."
    ) from last_err


async def ollama_chat_stream(
    messages: list,
    *,
    input_chars_for_sizing: int = 2000,
    num_predict: Optional[int] = None,
    temperature: float = 0.2,
    status: Optional[dict] = None,
) -> AsyncIterator[str]:
    """
    Streaming call. Yields raw content deltas (already stripped of template
    leaks token-by-token is not reliable, so leaks are stripped once at the
    end by the caller if it buffers the full text; callers doing true
    token-by-token UI streaming should treat individual deltas as best-effort).
    """
    cfg = get_offline_config()
    opts = _background_options(
        cfg["model"], temperature,
        num_predict or _size_aware_num_predict(input_chars_for_sizing))
    safe = protect_system_prompt(messages, effective_num_ctx(cfg["model"]))

    payload = {
        "model": cfg["model"],
        "messages": safe,
        "stream": True,
        "keep_alive": DEFAULT_KEEP_ALIVE,
        **ollama_request_options(cfg["model"], opts, background=True),
    }

    import json as _json

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(request_timeout_s(cfg["model"]), connect=CONNECT_TIMEOUT_S)
        ) as client:
            async with client.stream("POST", f"{cfg['base_url']}/api/chat", json=payload) as resp:
                resp.raise_for_status()
                strip = ThinkStripper()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        chunk = _json.loads(line)
                    except ValueError:
                        continue
                    delta = (chunk.get("message") or {}).get("content", "")
                    if delta:
                        cleaned = strip.feed(delta)
                        if cleaned:
                            yield cleaned
                    if chunk.get("done"):
                        if status is not None:
                            status["truncated"] = chunk.get("done_reason") == "length"
                        tail = strip.flush()
                        if tail:
                            yield tail
                        return
                tail = strip.flush()
                if tail:
                    yield tail
    except (httpx.TimeoutException, httpx.ConnectError) as e:
        raise OfflineModelError(
            f"Ollama did not respond within {REQUEST_TIMEOUT_S}s at {cfg['base_url']}. "
            "Check that Ollama is running and the model is loaded."
        ) from e
    except httpx.HTTPStatusError as e:
        raise OfflineModelError(
            f"Ollama returned {e.response.status_code}: {e.response.text[:300]}"
        ) from e


async def iter_ollama_chat_chunks(messages: list, model: str) -> AsyncIterator[dict]:
    """Ask/Plan Ollama stream. Async, keep_alive, per-model sampling, raw chunks.

    Yields each /api/chat JSON object so the caller can keep <think> events.
    Does not set num_predict: Ask answers use the model's own length.
    """
    base_url = ollama_connect_url(get_setting("ollama_base_url", DEFAULT_BASE_URL))
    ctx = effective_num_ctx(model)
    safe = protect_system_prompt(messages, ctx)
    sample = sampling_options(model, thinking=is_thinking(offline_think_level(model)))
    payload = {
        "model": model,
        "messages": safe,
        "stream": True,
        "keep_alive": DEFAULT_KEEP_ALIVE,
        **ollama_request_options(model, sample or None),
    }
    import json as _json

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(request_timeout_s(model), connect=CONNECT_TIMEOUT_S)
        ) as client:
            async with client.stream("POST", f"{base_url}/api/chat", json=payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        yield _json.loads(line)
                    except ValueError:
                        continue
    except (httpx.TimeoutException, httpx.ConnectError) as e:
        raise OfflineModelError(
            f"Ollama did not respond within {REQUEST_TIMEOUT_S}s at {base_url}. "
            "Check that Ollama is running and the model is loaded."
        ) from e
    except httpx.HTTPStatusError as e:
        raise OfflineModelError(
            f"Ollama returned {e.response.status_code}: {e.response.text[:300]}"
        ) from e
