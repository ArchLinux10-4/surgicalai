"""Image Studio router — GPT-powered image generation and editing.

Uses the OpenAI Responses API with the built-in `image_generation` tool
(official docs: /api/docs/guides/tools-image-generation). GPT-5.5 interprets
the prompt, optionally uses an uploaded image as edit context, and returns
the result as base64.

Design rules:
- Fully self-contained: only main.py registration touches existing code.
- Direct HTTPS call via httpx (no SDK-version dependency on `responses`).
- Every known real-world failure mode has an explicit, user-readable handler:
    * 403 "organization must be verified"  -> actionable message + fix link
    * moderation blocked                   -> clear content-policy message
    * slow generation / timeout            -> 180s budget + clean timeout error
    * text-only response (no image)        -> surface the model's text
    * expired/unknown previous_response_id -> "session expired" message
- `tool_choice` forces the image_generation tool: the model must always
  produce an image instead of optionally answering in text (docs: "To force
  the image generation tool call, set tool_choice to {type: image_generation}").
  Text can now only appear via refusals — the frontend labels it as such.
- Multi-turn editing: the client may send `previous_response_id` (docs:
  Multi-turn editing) so follow-up prompts edit the previous result. Requires
  OpenAI response storage, which is on by default (`store` is never disabled).
- Never raises to the client unhandled: all errors return structured JSON.
"""
import asyncio
import base64
import hashlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel

from database import get_setting, get_user_api_key
from crypto_utils import decrypt_api_key

logger = logging.getLogger("image_studio")

router = APIRouter()

OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"
OPENAI_FILES_URL = "https://api.openai.com/v1/files"
IMAGE_MODEL = "gpt-5.5"          # default — battle-tested, never changed
IMAGE_TOOL_MODEL = "gpt-image-2"  # pinned: accepts custom WIDTHxHEIGHT sizes on the tool
ALLOWED_IMAGE_MODELS = {
    "gpt-5.5",
    "gpt-5.6-sol",
    "gpt-5.6-terra",
    "gpt-5.6-luna",
}
REQUEST_TIMEOUT_S = 180          # blocking fallback; image generation routinely takes 30-120s
CREATE_TIMEOUT_S = 60            # background create returns quickly
JOB_DEADLINE_S = 240               # background poll budget, then cancel on OpenAI
POLL_INTERVAL_S = 2.0
MAX_POLL_ERRORS = 5
CANCEL_ATTEMPTS = 3
TOMBSTONE_TTL_S = 120
_TERMINAL = frozenset({"completed", "failed", "cancelled", "incomplete"})
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
MAX_INPUT_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB decoded — sanity cap

ALLOWED_INPUT_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}

MAX_INPUT_IMAGES = 5  # API supports multiple input_image items; cap for sanity

# Official values per docs (tools-image-generation). Anything else is ignored.
ALLOWED_QUALITIES = {"low", "medium", "high", "auto"}
ALLOWED_SIZES = {"auto", "1024x1024", "1536x1024", "1024x1536", "2048x2048"}
ALLOWED_OUTPUT_FORMATS = {"png", "jpeg", "webp"}
ALLOWED_BACKGROUNDS = {"transparent", "opaque"}
ALLOWED_ACTIONS = {"generate", "edit"}
ALLOWED_COMPLEXITY = {"low", "medium", "high"}
OPTIONAL_TOOL_PARAMS = (
    "background",
    "output_compression",
    "complexity",
    "moderation",
    "action",
    "safety_identifier",
    "quality",
    "size",
    "output_format",
)


@dataclass(frozen=True)
class ImageToolModel:
    qualities: frozenset
    complexity: bool


_BASE_Q = frozenset(ALLOWED_QUALITIES)
_TOP_Q = _BASE_Q | {"xhigh", "max"}
IMAGE_TOOL_MODELS = {
    "gpt-image-2": ImageToolModel(_BASE_Q, False),
    "gpt-image-2.5-flare": ImageToolModel(_TOP_Q, False),
    "gpt-image-2.5-sunburst": ImageToolModel(_TOP_Q, False),
    "gpt-image-2.6-flare": ImageToolModel(_TOP_Q, True),
    "gpt-image-2.6-sunburst": ImageToolModel(_TOP_Q, True),
}

_SIZE_RE = re.compile(r"^(\d{2,4})x(\d{2,4})$")


def _size_allowed(size: str) -> bool:
    if size in ALLOWED_SIZES:
        return True
    m = _SIZE_RE.match(size)
    if not m:
        return False
    w, h = int(m.group(1)), int(m.group(2))
    return (
        w % 16 == 0
        and h % 16 == 0
        and max(w, h) <= 3840
        and 655_360 <= w * h <= 8_294_400
        and max(w, h) <= 3 * min(w, h)
    )


class InputImage(BaseModel):
    base64: str
    mime: str


class ImageRequest(BaseModel):
    prompt: str
    model: str | None = None          # user-selected model; None → IMAGE_MODEL default
    # Multi-image: up to 5 reference images (new). Takes priority over legacy single fields.
    images: list[InputImage] | None = None
    # Legacy single-image fields — still accepted for backward compat
    image_base64: str | None = None   # bare base64, no data: prefix
    image_mime: str | None = None     # e.g. "image/jpeg"
    quality: str | None = None        # docs: low | medium | high | auto
    size: str | None = None  # auto | presets | WIDTHxHEIGHT (16px grid, gpt-image-2 rules)
    output_format: str | None = None  # docs: png | jpeg | webp
    previous_response_id: str | None = None  # multi-turn editing (docs: resp_…)
    image_model: str | None = None
    background: str | None = None
    output_compression: int | None = None
    action: str | None = None
    complexity: str | None = None
    moderation: str | None = None
    request_id: str | None = None  # client uuid for cancel coordination
    role_hint: str | None = None  # prepended to prompt when images are sent (first-turn roles)


class CancelRequest(BaseModel):
    request_id: str


@dataclass
class _Job:
    cancel: threading.Event
    response_id: str | None = None


# In-memory job registry — single-process assumption (same as middleware/rate_limiter.py).
_JOBS: dict[tuple[str, str], _Job] = {}
_TOMBS: dict[tuple[str, str], float] = {}
_JOBS_LOCK = threading.Lock()


def _flag(name: str) -> bool:
    return (get_setting(name, "") or "").strip().lower() in ("1", "true", "yes", "on")


def _flag_default_on(name: str) -> bool:
    v = (get_setting(name, "") or "").strip().lower()
    return v not in ("0", "false", "no", "off")


def _register_job(user_id: str, rid: str) -> _Job:
    now = time.time()
    with _JOBS_LOCK:
        for k, t in list(_TOMBS.items()):
            if now - t > TOMBSTONE_TTL_S:
                _TOMBS.pop(k, None)
        job = _Job(threading.Event())
        if _TOMBS.pop((user_id, rid), None) is not None:
            job.cancel.set()
        _JOBS[(user_id, rid)] = job
        return job


def _drop_job(user_id: str, rid: str) -> None:
    with _JOBS_LOCK:
        _JOBS.pop((user_id, rid), None)


def _dlog(msg: str) -> None:
    """Debug log — mirrors the pipeline convention of loud, greppable lines."""
    logger.info("[image_studio] %s", msg)


def _resolve_openai_key(user_id: str) -> str:
    """Per-user key only — no global fallback. Keys are never shared."""
    try:
        encrypted = get_user_api_key(user_id, "openai")
        if encrypted:
            key = decrypt_api_key(encrypted)
            if key:
                _dlog(f"key_resolution=user user_id={user_id}")
                return key
    except Exception as e:
        _dlog(f"key_resolution_failed user_id={user_id}: {e}")
    _dlog(f"no_per_user_key user_id={user_id} key_type=openai")
    return ""


def _error(code: str, detail: str, status: int = 200) -> dict:
    """Structured error payload. Always ok=False; frontend renders `detail`."""
    _dlog(f"error code={code} detail={detail[:200]}")
    return {"ok": False, "error_code": code, "detail": detail}


def _normalize_images(body: ImageRequest) -> list[InputImage]:
    """Merge legacy single-image fields into the images list. Returns unified list."""
    if body.images:
        return body.images[:MAX_INPUT_IMAGES]
    if body.image_base64:
        return [InputImage(base64=body.image_base64, mime=body.image_mime or "image/png")]
    return []


def _validate(body: ImageRequest) -> dict | None:
    """Returns an error dict if the request is invalid, else None."""
    if not body.prompt or not body.prompt.strip():
        return _error("empty_prompt", "Prompt is required.")
    if body.role_hint is not None:
        hint = body.role_hint.strip()
        if len(hint) > 500:
            return _error("bad_role_hint", "Image role note is too long.")
    images = _normalize_images(body)
    if len(images) > MAX_INPUT_IMAGES:
        return _error("too_many_images", f"Maximum {MAX_INPUT_IMAGES} images allowed.")
    for idx, img in enumerate(images):
        mime = (img.mime or "").lower()
        if mime not in ALLOWED_INPUT_MIMES:
            return _error(
                "bad_mime",
                f"Image {idx + 1}: unsupported type '{img.mime}'. "
                "Use PNG, JPEG, WebP, or GIF.",
            )
        try:
            raw = base64.b64decode(img.base64, validate=True)
        except Exception:
            return _error("bad_base64", f"Image {idx + 1} is not valid base64.")
        if len(raw) > MAX_INPUT_IMAGE_BYTES:
            return _error(
                "image_too_large",
                f"Image {idx + 1} is {len(raw) // (1024 * 1024)} MB — max is 20 MB.",
            )
        _dlog(f"input_image[{idx}] mime={mime} decoded_bytes={len(raw)}")
    if body.previous_response_id is not None:
        rid = body.previous_response_id.strip()
        if not rid or not rid.startswith("resp_") or len(rid) > 200:
            # A malformed id would silently produce an unrelated image —
            # fail loud instead so the user knows the session is broken.
            _dlog(f"previous_response_id invalid value={body.previous_response_id!r}")
            return _error(
                "bad_previous_response_id",
                "This edit session is no longer valid. "
                "Start a new session (↺ New session) and try again.",
            )
        _dlog(f"previous_response_id ok={rid}")
    if body.action == "edit" and not images and not body.previous_response_id:
        return _error(
            "action_needs_image",
            "Edit needs an uploaded image or an existing version.",
        )
    return None


def _build_tool(body: ImageRequest) -> tuple[dict, list[str]]:
    notes: list[str] = []
    model = body.image_model if body.image_model in IMAGE_TOOL_MODELS else IMAGE_TOOL_MODEL
    if body.image_model and model != body.image_model:
        _dlog(f"image_model ignored value={body.image_model!r}")
    caps = IMAGE_TOOL_MODELS[model]
    tool: dict = {"type": "image_generation", "model": model}

    q = body.quality
    if q and q != "auto":
        if q in caps.qualities:
            tool["quality"] = q
            _dlog(f"quality applied={q}")
        elif q in ("xhigh", "max"):
            tool["quality"] = "high"
            notes.append(f"{q} quality needs GPT Image 2.5 or newer; used high.")
        else:
            _dlog(f"quality ignored value={q!r}")

    if body.size and body.size != "auto" and _size_allowed(body.size):
        tool["size"] = body.size
        _dlog(f"size applied={body.size}")
    elif body.size and body.size != "auto":
        _dlog(f"size ignored value={body.size!r}")

    fmt = body.output_format if body.output_format in ALLOWED_OUTPUT_FORMATS else None
    if body.output_format and fmt is None:
        _dlog(f"output_format ignored value={body.output_format!r}")
    if body.background == "transparent":
        tool["background"] = "transparent"
        if fmt == "jpeg":
            fmt = "png"
            notes.append("Transparent background needs PNG or WebP; used PNG.")
    elif body.background == "opaque":
        tool["background"] = "opaque"
    if fmt:
        tool["output_format"] = fmt
        _dlog(f"output_format applied={fmt}")

    c = body.output_compression
    if isinstance(c, int) and not isinstance(c, bool):
        c = max(0, min(100, c))
        if tool.get("output_format") in ("jpeg", "webp") and c != 100:
            tool["output_compression"] = c
            _dlog(f"output_compression applied={c}")
        elif c != 100:
            _dlog(f"output_compression ignored format={tool.get('output_format', 'png')}")

    if body.action in ALLOWED_ACTIONS:
        tool["action"] = body.action
        _dlog(f"action applied={body.action}")
    if body.complexity in ALLOWED_COMPLEXITY:
        if caps.complexity:
            tool["complexity"] = body.complexity
            _dlog(f"complexity applied={body.complexity}")
        else:
            notes.append("Complexity needs GPT Image 2.6; ignored.")
    if body.moderation == "low":
        tool["moderation"] = "low"
        _dlog("moderation applied=low")
    return tool, notes


def _build_request(
    body: ImageRequest,
    file_ids: list[str] | None = None,
    safety_identifier: str | None = None,
    background: bool = False,
) -> tuple[dict, list[str]]:
    resolved_model = body.model if body.model in ALLOWED_IMAGE_MODELS else IMAGE_MODEL
    _dlog(
        f"model_resolution requested={body.model!r} resolved={resolved_model} "
        f"rejected={body.model not in ALLOWED_IMAGE_MODELS and body.model is not None}"
    )

    images = _normalize_images(body)
    hint = (body.role_hint or "").strip() if images else ""
    prompt_text = body.prompt.strip()
    if hint:
        prompt_text = f"{hint}\n\n{prompt_text}"
    content: list[dict] = [{"type": "input_text", "text": prompt_text}]
    if file_ids and len(file_ids) == len(images):
        for fid in file_ids:
            content.append({"type": "input_image", "file_id": fid})
    else:
        for img in images:
            data_url = f"data:{img.mime};base64,{img.base64}"
            content.append({"type": "input_image", "image_url": data_url})
    _dlog(f"content_items text=1 images={len(images)} file_ids={bool(file_ids)}")

    tool, notes = _build_tool(body)
    payload = {
        "model": resolved_model,
        "input": [{"role": "user", "content": content}],
        "tools": [tool],
        "tool_choice": {"type": "image_generation"},
    }
    if body.previous_response_id:
        payload["previous_response_id"] = body.previous_response_id.strip()
    if safety_identifier:
        payload["safety_identifier"] = safety_identifier
    if background:
        payload["background"] = True

    _dlog(
        f"payload model={resolved_model} tool_model={tool.get('model')} "
        f"input_images={len(images)} prompt_len={len(body.prompt)} role_hint_len={len(hint)} "
        f"quality={tool.get('quality', 'auto')} size={tool.get('size', 'auto')} "
        f"format={tool.get('output_format', 'png')} background={tool.get('background', 'auto')} "
        f"complexity={tool.get('complexity', 'auto')} chained={bool(body.previous_response_id)} "
        f"tool_choice=image_generation"
    )
    return payload, notes


def _build_payload(
    body: ImageRequest,
    file_ids: list[str] | None = None,
    safety_identifier: str | None = None,
) -> dict:
    return _build_request(body, file_ids, safety_identifier)[0]


def _parse_openai_error(body_text: str) -> dict:
    try:
        d = json.loads(body_text)
        e = d.get("error") if isinstance(d, dict) else None
        return e if isinstance(e, dict) else {}
    except Exception:
        return {}


def _delete_files(file_ids: list[str], api_key: str) -> None:
    for fid in file_ids:
        try:
            httpx.delete(
                f"{OPENAI_FILES_URL}/{fid}",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=30,
            )
        except Exception as e:
            _dlog(f"file_delete_failed id={fid} err={e}")


def _upload_input_files(images: list[InputImage], api_key: str) -> list[str] | None:
    uploaded: list[str] = []
    for idx, img in enumerate(images):
        try:
            raw = base64.b64decode(img.base64, validate=True)
        except Exception:
            _delete_files(uploaded, api_key)
            return None
        ext = (img.mime or "image/png").split("/")[-1].replace("jpeg", "jpg")
        try:
            resp = httpx.post(
                OPENAI_FILES_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                data={"purpose": "vision"},
                files={"file": (f"input{idx}.{ext}", raw, img.mime)},
                timeout=60,
            )
        except Exception as e:
            _dlog(f"file_upload_network_failed idx={idx} err={e}")
            _delete_files(uploaded, api_key)
            return None
        if resp.status_code != 200:
            _dlog(f"file_upload_failed idx={idx} status={resp.status_code} body={resp.text[:200]}")
            _delete_files(uploaded, api_key)
            return None
        try:
            fid = resp.json().get("id")
        except Exception:
            fid = None
        if not fid:
            _delete_files(uploaded, api_key)
            return None
        uploaded.append(fid)
    return uploaded


def _is_terminal(data: dict) -> bool:
    st = data.get("status")
    if st:
        return st in _TERMINAL
    return bool(data.get("output"))


def _get_response(rid: str, api_key: str):
    return httpx.get(
        f"{OPENAI_RESPONSES_URL}/{rid}",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=30,
    )


def _cancel_response(rid: str, api_key: str) -> str | None:
    for attempt in range(CANCEL_ATTEMPTS):
        try:
            r = httpx.post(
                f"{OPENAI_RESPONSES_URL}/{rid}/cancel",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=30,
            )
            if r.status_code == 200:
                st = r.json().get("status")
                _dlog(f"cancel response_id={rid} status={st}")
                return st
            _dlog(f"cancel_http_{r.status_code} response_id={rid} body={r.text[:200]}")
            if r.status_code in (400, 404, 409):
                break
        except Exception as e:
            _dlog(f"cancel_error response_id={rid} attempt={attempt} err={e}")
        time.sleep(1)
    try:
        st = _get_response(rid, api_key).json().get("status")
        return st if st in _TERMINAL else None
    except Exception:
        return None


def _background_fallback(resp, payload: dict) -> bool:
    if resp.status_code != 400 or not payload.get("background"):
        return False
    err = _parse_openai_error(resp.text)
    param = str(err.get("param") or "").lower()
    if param.startswith("tools"):
        return False
    if "background" not in resp.text.lower():
        return False
    return True


def _post_responses(payload: dict, api_key: str):
    timeout = CREATE_TIMEOUT_S if payload.get("background") else REQUEST_TIMEOUT_S
    return httpx.post(
        OPENAI_RESPONSES_URL,
        json=payload,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=timeout,
    )


def _finalize_terminal(
    data: dict,
    tool: dict,
    notes: list[str],
    tool_model: str,
    cancellable: bool | None = None,
) -> dict:
    try:
        from services.usage_meter import record_openai_response_usage
        record_openai_response_usage(data, tool_model, purpose="image")
    except Exception:
        pass
    st = data.get("status")
    if st == "failed":
        err_obj = data.get("error")
        if isinstance(err_obj, dict):
            return _map_api_error(200, json.dumps({"error": err_obj}), tool_model)
        msg = err_obj if isinstance(err_obj, str) else "unknown error"
        return _map_api_error(200, msg, tool_model)
    if st == "cancelled":
        out = _error("cancelled", "Generation was cancelled.")
    elif st == "incomplete":
        out = _extract_result(data, tool, notes)
    else:
        out = _extract_result(data, tool, notes)
    if cancellable is not None and isinstance(out, dict):
        out["cancellable"] = cancellable
    return out


def _poll_background_job(
    data: dict,
    api_key: str,
    job: _Job | None,
    tool: dict,
    notes: list[str],
    tool_model: str,
) -> dict:
    rid_oai = data.get("id")
    if job:
        job.response_id = rid_oai
    deadline = time.time() + JOB_DEADLINE_S
    errors = 0
    while True:
        if job and job.cancel.is_set():
            if rid_oai:
                _cancel_response(rid_oai, api_key)
            return _error("cancelled", "Generation cancelled.")
        if time.time() > deadline:
            if rid_oai:
                _cancel_response(rid_oai, api_key)
            return _error(
                "timeout",
                f"Image generation timed out after {JOB_DEADLINE_S}s and was cancelled on OpenAI.",
            )
        if job:
            job.cancel.wait(POLL_INTERVAL_S)
        else:
            time.sleep(POLL_INTERVAL_S)
        if job and job.cancel.is_set():
            continue
        if not rid_oai:
            return _error("bad_json", "OpenAI returned a background response without an id.")
        try:
            r = _get_response(rid_oai, api_key)
            if r.status_code != 200:
                raise RuntimeError(f"http {r.status_code}")
            data = r.json()
            errors = 0
        except Exception as e:
            errors += 1
            _dlog(f"poll_error n={errors} err={e}")
            if errors >= MAX_POLL_ERRORS:
                _cancel_response(rid_oai, api_key)
                return _error(
                    "network_error",
                    "Lost contact with OpenAI while waiting; the job was cancelled.",
                )
            continue
        if _is_terminal(data):
            st = data.get("status")
            if st == "cancelled":
                return _error("cancelled", "Generation was cancelled.")
            return _finalize_terminal(data, tool, notes, tool_model, cancellable=True)


def _run_openai_job(
    payload: dict,
    api_key: str,
    tool: dict,
    notes: list[str],
    tool_model: str,
    job: _Job | None,
    use_bg: bool,
) -> tuple[dict, str, str | None]:
    """Returns (result_dict, run_mode, openai_response_id). run_mode is background|blocking."""
    blocking_fallback = False
    resp = None
    try:
        resp = _post_responses(payload, api_key)
        if (
            resp.status_code == 400
            and "safety_identifier" in payload
            and "safety_identifier" in resp.text.lower()
        ):
            _dlog("retry_without_safety_identifier")
            payload.pop("safety_identifier", None)
            resp = _post_responses(payload, api_key)
        if _background_fallback(resp, payload):
            _dlog("background_refused fallback_to_blocking")
            payload.pop("background", None)
            blocking_fallback = True
            resp = _post_responses(payload, api_key)
    except httpx.TimeoutException:
        return (
            _error(
                "timeout",
                f"Image generation timed out after "
                f"{CREATE_TIMEOUT_S if use_bg else REQUEST_TIMEOUT_S}s.",
            ),
            "blocking" if blocking_fallback else ("background" if use_bg else "blocking"),
            None,
        )
    except Exception as e:
        return _error("network_error", f"Could not reach OpenAI: {e}"), "blocking", None

    if resp is None:
        return _error("network_error", "Could not reach OpenAI."), "blocking", None

    if resp.status_code != 200:
        return _map_api_error(resp.status_code, resp.text, tool_model), "blocking", None

    try:
        data = resp.json()
    except Exception:
        return _error("bad_json", "OpenAI returned an unreadable response."), "blocking", None

    run_mode = "blocking" if blocking_fallback or not use_bg else "background"
    rid_oai = data.get("id")

    if run_mode == "background" and not _is_terminal(data):
        result = _poll_background_job(data, api_key, job, tool, notes, tool_model)
        return result, run_mode, rid_oai

    if data.get("status") == "failed":
        result = _finalize_terminal(data, tool, notes, tool_model)
    else:
        result = _extract_result(data, tool, notes)

    if blocking_fallback and isinstance(result, dict):
        result["cancellable"] = False
    elif run_mode == "background" and isinstance(result, dict):
        result["cancellable"] = True

    return result, run_mode, rid_oai


def _extract_result(
    data: dict,
    tool: dict | None = None,
    notes: list[str] | None = None,
) -> dict:
    """Extracts image and/or text from a Responses API result.

    Docs contract: response.output is a list; image results are items with
    type == "image_generation_call" and the base64 image in `.result`.
    The model may legally answer text-only (refusal / clarifying question),
    so text is always collected as a fallback.
    """
    output = data.get("output") or []
    _dlog(f"extract output_items={len(output)} types={[o.get('type') for o in output]}")

    image_b64 = None
    output_format = "png"
    call_item = None
    for item in output:
        if item.get("type") == "image_generation_call":
            call_item = item
            status = item.get("status")
            _dlog(f"image_generation_call status={status}")
            if item.get("result"):
                image_b64 = item["result"]
                output_format = item.get("output_format") or "png"
                break

    text_parts = []
    for item in output:
        if item.get("type") == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text" and part.get("text"):
                    text_parts.append(part["text"])
    text = "\n".join(text_parts).strip()

    # The Responses API response id (resp_…) — returned to the client so the
    # next prompt can chain onto this turn via previous_response_id.
    response_id = data.get("id") or ""
    _dlog(
        f"extract image_found={bool(image_b64)} text_len={len(text)} "
        f"response_id={response_id or 'MISSING'}"
    )

    t = tool or {}
    call = call_item or {}
    applied = {
        "model": t.get("model"),
        "size": call.get("size") or t.get("size"),
        "quality": call.get("quality") or t.get("quality"),
        "background": call.get("background") or t.get("background"),
        "output_format": call.get("output_format") or t.get("output_format") or "png",
        "action": call.get("action") or t.get("action"),
        "revised_prompt": call.get("revised_prompt"),
    }

    if image_b64:
        return {
            "ok": True,
            "image_base64": image_b64,
            "image_mime": f"image/{output_format}",
            "text": text,
            "response_id": response_id,
            "applied": applied,
            "notes": notes or [],
        }
    err = call.get("error")
    if isinstance(err, dict) and err and not image_b64:
        tool_model = t.get("model")
        return _map_api_error(200, json.dumps({"error": err}), tool_model)
    if text:
        # tool_choice forces the image tool, so reaching here means the model
        # refused (e.g. content policy). Surface its explanation — the
        # frontend renders it under a "no image was generated" warning label.
        return _error("no_image_text_response", text)
    return _error(
        "no_image",
        "The model returned neither an image nor an explanation. Try rephrasing.",
    )


def _map_api_error(status_code: int, body_text: str, tool_model: str | None = None) -> dict:
    """Maps documented OpenAI error responses to actionable messages."""
    lower = body_text.lower()
    err = _parse_openai_error(body_text)

    if status_code == 403 and "verified" in lower:
        return _error(
            "org_not_verified",
            "Your OpenAI organization must be verified to use image generation. "
            "Visit https://platform.openai.com/settings/organization/general and "
            "click Verify Organization. Note: access can take ~15 minutes to "
            "propagate after verifying; generating a fresh API key can help.",
        )

    if err.get("code") == "moderation_blocked":
        detail = (
            "The request was blocked by OpenAI's content policy. "
            "Adjust the prompt or image and try again."
        )
        md = err.get("moderation_details")
        if isinstance(md, dict):
            stage = md.get("moderation_stage") or "unknown"
            cats = md.get("categories") or []
            if cats:
                detail += f" (blocked at the {stage} stage: {', '.join(cats)})"
        return _error("moderation_blocked", detail)

    if status_code == 400:
        param = str(err.get("param") or "").lower()
        msg = str(err.get("message") or "").lower()
        for p in OPTIONAL_TOOL_PARAMS:
            if p == "background" and param == "background":
                continue
            if p in param or (
                ("unknown parameter" in msg or "unsupported parameter" in msg) and p in msg
            ):
                return _error(
                    "param_unsupported",
                    f"OpenAI rejected the '{p}' option for this request. "
                    "Reset it and try again.",
                )

    if (
        tool_model
        and tool_model.lower() in lower
        and status_code in (400, 403, 404)
    ):
        return _error(
            "image_model_unavailable",
            f"Your OpenAI key cannot use {tool_model}. Choose GPT Image 2 and try again.",
        )

    if "moderation" in lower or "content_policy" in lower or "safety" in lower:
        return _error(
            "moderation_blocked",
            "The request was blocked by OpenAI's content policy. "
            "Adjust the prompt or image and try again.",
        )
    if "previous response" in lower and ("not found" in lower or "not_found" in lower):
        # Chained edit references a response OpenAI no longer has (expired,
        # deleted, or a zero-data-retention org). Session cannot continue.
        return _error(
            "session_expired",
            "This edit session has expired on OpenAI's side. "
            "Start a new session (↺ New session) and re-upload your image.",
        )
    if status_code == 401:
        return _error("bad_key", "OpenAI rejected the API key. Check it in Settings.")
    if status_code == 429:
        return _error("rate_limited", "OpenAI rate limit or quota hit. Try again shortly.")
    return _error(
        "openai_error",
        f"OpenAI returned HTTP {status_code}: {body_text[:300]}",
    )


@router.post("/generate")
def generate_image(body: ImageRequest, request: Request):
    """Generate a new image, or edit the uploaded one, from a text prompt."""
    user_id = getattr(request.state, "user_id", "")
    is_admin = getattr(request.state, "is_admin", False)

    # Non-admin users cannot override model — silently force default
    if body.model and not is_admin:
        _dlog(f"model_override_denied user_id={user_id} requested={body.model!r} is_admin={is_admin}")
        body.model = None  # will resolve to IMAGE_MODEL (gpt-5.5) in _build_payload

    _dlog(f"request user_id={user_id} is_admin={is_admin} mode={'edit' if _normalize_images(body) else 'generate'} requested_model={body.model!r}")

    invalid = _validate(body)
    if invalid:
        return invalid

    api_key = _resolve_openai_key(user_id)
    if not api_key:
        return _error(
            "no_api_key",
            "No OpenAI API key configured. Add one in Settings to use Image Studio.",
        )

    audit_images = _normalize_images(body)
    file_ids = None
    if audit_images and _flag("image_studio_use_file_ids"):
        file_ids = _upload_input_files(audit_images, api_key)

    rid = None
    if body.request_id:
        raw_rid = body.request_id.strip()
        if _REQUEST_ID_RE.match(raw_rid):
            rid = raw_rid
        else:
            _dlog(f"request_id invalid value={body.request_id!r}")

    safety_id = (
        hashlib.sha256(f"surgicalai:{user_id}".encode()).hexdigest()
        if user_id
        else None
    )
    use_bg = _flag_default_on("image_studio_background")
    payload, notes = _build_request(
        body,
        file_ids=file_ids,
        safety_identifier=safety_id,
        background=use_bg,
    )
    tool = payload["tools"][0]
    tool_model = tool.get("model")

    job = _register_job(user_id, rid) if (rid and user_id) else None
    started = time.time()
    try:
        result, run_mode, oai_rid = _run_openai_job(
            payload, api_key, tool, notes, tool_model, job, use_bg,
        )
    finally:
        if rid and user_id:
            _drop_job(user_id, rid)
        if file_ids and _flag("image_studio_delete_uploads"):
            _delete_files(file_ids, api_key)

    elapsed = time.time() - started
    outcome = "ok" if result.get("ok") else result.get("error_code", "error")

    try:
        _dlog(
            f"audit user_id={user_id} model={payload['model']} "
            f"image_model={tool_model} ok={result.get('ok')} "
            f"openai_mode={run_mode} request_id={rid or '-'} response_id={oai_rid or '-'} "
            f"outcome={outcome} cancelled={outcome == 'cancelled'} "
            f"mode={'edit' if audit_images else 'generate'} "
            f"input_images={len(audit_images)} "
            f"role_hint_len={len((body.role_hint or '').strip()) if audit_images else 0} "
            f"chained={bool(body.previous_response_id)} "
            f"quality={body.quality or 'auto'} size={body.size or 'auto'} "
            f"format={body.output_format or 'png'} "
            f"background={body.background or 'auto'} "
            f"complexity={body.complexity or 'auto'} action={body.action or 'auto'} "
            f"notes={len(notes)} elapsed={elapsed:.1f}s "
            f"image_b64_len={len(result.get('image_base64') or '')} "
            f"prompt={body.prompt.strip()[:120]!r}"
        )
    except Exception:
        pass

    return result


@router.post("/cancel")
async def cancel_image(body: CancelRequest, request: Request):
    user_id = getattr(request.state, "user_id", "")
    rid = body.request_id.strip()
    if not _REQUEST_ID_RE.match(rid):
        return {"ok": False, "found": False, "confirmed": False, "mode": "unknown", "status": None}

    with _JOBS_LOCK:
        job = _JOBS.get((user_id, rid))
        if job is None:
            _TOMBS[(user_id, rid)] = time.time()
        else:
            job.cancel.set()
        oai_id = job.response_id if job else None

    if job is None:
        return {"ok": True, "found": False, "confirmed": False, "mode": "unknown", "status": None}

    if not oai_id:
        return {
            "ok": True,
            "found": True,
            "confirmed": False,
            "mode": "pending_or_blocking",
            "status": None,
        }

    api_key = _resolve_openai_key(user_id)
    if not api_key:
        return {"ok": True, "found": True, "confirmed": False, "mode": "background", "status": None}

    status = await asyncio.to_thread(_cancel_response, oai_id, api_key)
    return {
        "ok": True,
        "found": True,
        "confirmed": status == "cancelled",
        "mode": "background",
        "status": status,
    }
