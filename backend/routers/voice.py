"""Voice input: transcribe uploaded audio with the user's OpenAI API key."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from openai import AuthenticationError, OpenAI

from crypto_utils import decrypt_api_key
from database import _dlog, get_user_api_key

router = APIRouter()

MAX_AUDIO_BYTES = 20 * 1024 * 1024
TRANSCRIBE_MODEL = "whisper-1"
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
        return {"text": ""}

    client = _client_for(key)
    try:
        result = await asyncio.to_thread(
            client.audio.transcriptions.create,
            model=TRANSCRIBE_MODEL,
            file=(f"voice.{ext}", data, ctype),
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

    text = (getattr(result, "text", None) or "").strip()
    return {"text": text}