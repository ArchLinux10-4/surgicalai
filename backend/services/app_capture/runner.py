"""Run one screenshot_app call: always ask, wait for client JPEG, yield done."""
import asyncio
import time

from .constants import APPROVAL_TIMEOUT_S, MAX_CALLS_PER_TURN, RESPONSE_TYPE
from .gate import screenshot_app_available
from services.cli_approval import inbox_closed, poll_client_message

REJECT_NOTE = (
    "REJECTED: the user rejected the SurgicalAI screenshot. "
    "Do not retry unless they ask."
)
TIMEOUT_NOTE = "REJECTED: the user did not answer the screenshot approval request."
NO_INBOX_NOTE = (
    "This action needs the user's approval, which is not available on this "
    "connection. Ask the user to describe what they see, or to open the app in "
    "the browser and try again."
)
NO_IMAGE_NOTE = (
    "The user approved, but no screenshot arrived. Ask them to try again."
)


async def wait_app_capture_decision(client_inbox, timeout: float | None = APPROVAL_TIMEOUT_S) -> dict:
    """Wait for app_capture_cli_response. Image travels on the approve frame."""
    if client_inbox is None:
        return {"action": "no_inbox", "image_jpeg_b64": ""}
    try:
        while True:
            client_inbox.get_nowait()
    except Exception:
        pass
    deadline = None if timeout is None else time.time() + timeout
    while deadline is None or time.time() < deadline:
        if inbox_closed(client_inbox):
            return {"action": "no_inbox", "image_jpeg_b64": ""}
        msg = await poll_client_message(client_inbox, deadline)
        if not isinstance(msg, dict) or msg.get("type") != RESPONSE_TYPE:
            continue
        action = str(msg.get("action") or "").lower()
        if action == "approve":
            image = msg.get("image_jpeg_b64") or ""
            if not isinstance(image, str):
                image = ""
            return {"action": "approve", "image_jpeg_b64": image.strip()}
        if action == "reject":
            return {"action": "reject", "image_jpeg_b64": ""}
    return {"action": "timeout", "image_jpeg_b64": ""}


async def run_app_capture_call(
    data,
    mode,
    calls_so_far,
    client_inbox,
    *,
    user_id="",
    dlog=None,
    session_id="",
    model="",
    timeout=APPROVAL_TIMEOUT_S,
    offline_ok=False,
):
    """Yield client events, then exactly one app_capture_done dict. Never raises."""
    del data, mode  # no args; mode does not change approval
    waited = 0.0

    def done(note, run=False, **extra):
        return {
            "type": "app_capture_done",
            "run": run,
            "note": note,
            "waited_s": round(waited, 3),
            **extra,
        }

    # The offline pipeline passes offline_ok for its models that take images.
    if not offline_ok and not screenshot_app_available(user_id, model):
        yield done("screenshot_app is not available for this model.")
        return
    if calls_so_far >= MAX_CALLS_PER_TURN:
        yield done("LIMIT: screenshot_app call limit reached for this turn.")
        return

    yield {
        "type": "app_capture_approval_needed",
        "session_id": session_id,
        "summary": "screenshot SurgicalAI",
    }
    started = time.perf_counter()
    choice = await wait_app_capture_decision(client_inbox, timeout)
    waited += time.perf_counter() - started
    if choice["action"] != "approve":
        yield done({
            "no_inbox": NO_INBOX_NOTE,
            "timeout": TIMEOUT_NOTE,
        }.get(choice["action"], REJECT_NOTE))
        return

    image = choice.get("image_jpeg_b64") or ""
    if not image:
        yield done(NO_IMAGE_NOTE)
        return

    if dlog is not None:
        try:
            dlog(
                "app_capture_call",
                session_id=session_id,
                user_id=user_id,
                ok=True,
                image_chars=len(image),
            )
        except Exception:
            pass

    yield done(
        "Screenshot of the SurgicalAI UI the user is looking at.",
        run=True,
        image_jpeg_b64=image,
    )
