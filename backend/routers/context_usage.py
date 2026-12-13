"""POST /api/chat/context-usage — read-only context meter endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from services.session_auth import require_session_access_from_request

router = APIRouter()


@router.post("/context-usage")
async def context_usage(req: dict, request: Request):
    """Return provider-accurate context usage for the composer meter.

    Body: {session_id, message, mode, enable_web_research?}
    Never inserts chat messages or writes settings.
    """
    session_id = str(req.get("session_id") or "").strip()
    if not session_id:
        return JSONResponse({"detail": "session_id required"}, status_code=400)

    require_session_access_from_request(session_id, request)
    user_id = getattr(request.state, "user_id", None) or ""

    message = req.get("message")
    if message is None:
        message = ""
    elif not isinstance(message, str):
        message = str(message)

    mode = str(req.get("mode") or "edit").lower().strip()
    enable_web_research = req.get("enable_web_research", None)
    if enable_web_research is not None:
        enable_web_research = bool(enable_web_research)

    from services.context_usage import build_context_usage_report

    report = await build_context_usage_report(
        session_id=session_id,
        message=message,
        mode=mode,
        user_id=user_id,
        enable_web_research=enable_web_research,
    )
    return report
