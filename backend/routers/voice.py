"""Voice input: transcribe uploaded audio with the user's OpenAI API key."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from openai import AuthenticationError, NotFoundError, OpenAI, PermissionDeniedError

from crypto_utils import decrypt_api_key
from database import _dlog, get_user_api_key

router = APIRouter()

MAX_AUDIO_BYTES = 20 * 1024 * 1024
# gpt-transcribe first; whisper-1 until account access or Feb 2027 shutdown.
TRANSCRIBE_MODELS = ("gpt-transcribe", "whisper-1")
MIN_AUDIO_BYTES = 1000

_EXT = {
    "audio/webm": "webm",
    "video/webm": "webm",
    "audio/mp4": "mp4",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/ogg": "ogg",
}


def _openai_key(user_id: str) -> str:
    if not user_id:
        return ""
    encrypted = get_user_api_key(user_id, "openai")
    if not encrypted:
        return ""
    try:
        return decrypt_api_key(encrypted)
    except Exception:
        _dlog("voice_key_decrypt_failed", user_id=user_id)
        return ""


def _client_for(key: str) -> OpenAI:
    return OpenAI(api_key=key, timeout=120.0)


def _normalize_content_type(raw: str | None) -> tuple[str, str]:
    ctype = (raw or "application/octet-stream").split(";")[0].strip().lower()
    ext = _EXT.get(ctype)
    if not ext:
        return "", ""
    return ctype, ext


def _transcribe_sync(client: OpenAI, ext: str, data: bytes, ctype: str):
    last_model_exc: Exception | None = None
    for model in TRANSCRIBE_MODELS:
        try:
            result = client.audio.transcriptions.create(
                model=model,
                file=(f"voice.{ext}", data, ctype),
            )
            return result, model
        except AuthenticationError:
            raise
        except (NotFoundError, PermissionDeniedError) as exc:
            last_model_exc = exc
            continue
    if last_model_exc:
        raise last_model_exc
    raise RuntimeError("no transcription model configured")


def _usage_field(usage, name: str) -> int:
    value = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, 0)
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _record_voice_usage(user_id: str, model: str, result) -> None:
    """Log the billed transcription call. usage_meter does not patch audio calls.

    Token models report input/output tokens. Duration-billed models (whisper-1)
    report seconds only, so they are recorded with zero tokens and estimated=True:
    the call shows up for the user instead of being invisible, and its cost stays
    unpriced until the price table can price audio.
    """
    try:
        import uuid

        from services.usage_context import UsageCtx
        from services.usage_meter import record_manual

        usage = getattr(result, "usage", None)
        in_tokens = _usage_field(usage, "input_tokens") if usage is not None else 0
        out_tokens = _usage_field(usage, "output_tokens") if usage is not None else 0
        record_manual(
            "openai",
            model,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            purpose="voice",
            estimated=not (in_tokens or out_tokens),
            unattributed=False,
            ctx=UsageCtx(
                session_id="", user_id=user_id, turn_id=str(uuid.uuid4()), purpose="voice",
            ),
        )
    except Exception as exc:
        _dlog("voice_usage_record_failed", user_id=user_id, error=type(exc).__name__)


@router.post("/transcribe")
async def transcribe(request: Request, file: UploadFile = File(...)):
    user_id = getattr(request.state, "user_id", "") or ""
    key = _openai_key(user_id)
    if not key:
        raise HTTPException(
            status_code=400,
            detail="Add an OpenAI API key in Settings to use voice input.",
        )

    ctype, ext = _normalize_content_type(file.content_type)
    if not ext:
        raise HTTPException(status_code=415, detail="Unsupported audio type.")

    data = await file.read()
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Audio file is too large.")
    if len(data) < MIN_AUDIO_BYTES:
        raise HTTPException(
            status_code=400,
            detail="No audio was recorded. Try again.",
        )

    client = _client_for(key)
    try:
        result, model = await asyncio.to_thread(
            _transcribe_sync, client, ext, data, ctype
        )
    except AuthenticationError:
        raise HTTPException(
            status_code=400,
            detail="OpenAI rejected your API key. Re-enter it in Settings.",
        )
    except Exception as exc:
        _dlog("voice_transcribe_failed", user_id=user_id, error=type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail="Voice transcription failed. Try again in a moment.",
        )

    _record_voice_usage(user_id, model, result)
    text = (getattr(result, "text", None) or "").strip()
    _dlog(
        "voice_transcribe",
        user_id=user_id,
        bytes=len(data),
        content_type=ctype,
        model=model,
        text_len=len(text),
    )
    return {"text": text}