"""Agent process list, stream, and settings. Local installs only."""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from services.process_cli import (
    load_allowlist,
    process_agent_tools_enabled,
    save_allowlist,
)
from services import process_manager as pm
from services.session_auth import require_session_access_from_request

router = APIRouter()


def _guard_local_only():
    from database import USE_POSTGRES
    if USE_POSTGRES:
        raise HTTPException(status_code=404, detail="Not available on hosted deployments.")


def _user_id(request: Request) -> str:
    user_id = getattr(request.state, "user_id", "") or ""
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user_id


class SettingsBody(BaseModel):
    enabled: bool | None = None
    allowlist: list | None = None


@router.get("/settings")
def get_settings(request: Request):
    _guard_local_only()
    uid = _user_id(request)
    return {
        "enabled": process_agent_tools_enabled(),
        "allowlist": load_allowlist(uid),
    }


@router.put("/settings")
def put_settings(request: Request, body: SettingsBody):
    _guard_local_only()
    uid = _user_id(request)
    from database import set_setting
    if body.enabled is not None:
        set_setting("process_agent_tools", "true" if body.enabled else "false")
    if body.allowlist is not None:
        save_allowlist(uid, body.allowlist)
    return get_settings(request)


@router.get("")
def list_session_processes(request: Request, session_id: str):
    _guard_local_only()
    require_session_access_from_request(session_id, request)
    rows = pm.list_processes(session_id)
    for row in rows:
        urls = pm.live_urls(row["id"])
        if urls:
            row["urls"] = urls
    return {"processes": rows}


@router.get("/{process_id}/output")
def process_output(request: Request, process_id: str, since: int = 0):
    _guard_local_only()
    row = pm.get_process(process_id)
    if not row:
        raise HTTPException(status_code=404, detail="Process not found.")
    require_session_access_from_request(row["session_id"], request)
    return pm.read_output(process_id, since=since)


@router.get("/{process_id}/stream")
async def stream_process(request: Request, process_id: str, since: int = 0):
    _guard_local_only()
    row = pm.get_process(process_id)
    if not row:
        raise HTTPException(status_code=404, detail="Process not found.")
    require_session_access_from_request(row["session_id"], request)

    async def gen():
        cursor = since
        while True:
            if await request.is_disconnected():
                break
            out = pm.read_output(process_id, since=cursor)
            chunk = out.get("plain") or ""
            if chunk:
                payload = {
                    "type": "process_output",
                    "text": chunk,
                    "since": cursor,
                    "next_since": out.get("next_since", cursor),
                }
                yield f"data: {json.dumps(payload)}\n\n"
                cursor = int(out.get("next_since") or cursor)
            row_now = pm.get_process(process_id)
            if row_now and row_now.get("status") != "running":
                done = {"type": "process_stream_done", "exit_code": row_now.get("exit_code")}
                yield f"data: {json.dumps(done)}\n\n"
                break
            yield ": heartbeat\n\n"
            await asyncio.sleep(15)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/{process_id}/stop")
def stop_process(request: Request, process_id: str):
    _guard_local_only()
    row = pm.get_process(process_id)
    if not row:
        raise HTTPException(status_code=404, detail="Process not found.")
    require_session_access_from_request(row["session_id"], request)
    return pm.stop(process_id, stopped_by="user")


@router.delete("/{process_id}")
def clear_process(request: Request, process_id: str):
    _guard_local_only()
    row = pm.get_process(process_id)
    if not row:
        raise HTTPException(status_code=404, detail="Process not found.")
    require_session_access_from_request(row["session_id"], request)
    pm.delete_row(process_id)
    return {"ok": True}