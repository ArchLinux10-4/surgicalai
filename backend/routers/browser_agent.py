"""Settings and stop for the use_browser tool. Local installs only."""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from services.session_auth import require_session_access_from_request

router = APIRouter()


def _guard_local_only() -> None:
    from services.inapp_browser import browser_enabled
    if not browser_enabled():
        raise HTTPException(status_code=404, detail="Not available on hosted deployments.")


def _user_id(request: Request) -> str:
    user_id = getattr(request.state, "user_id", "") or ""
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user_id


class SettingsBody(BaseModel):
    enabled: bool | None = None
    allowed_hosts: list[str] | None = None


class StopBody(BaseModel):
    session_id: str


@router.get("/settings")
def get_settings(request: Request):
    _guard_local_only()
    from services.browser_agent.gate import browser_agent_available
    from services.browser_agent.runner import load_allowed_hosts
    return {"enabled": browser_agent_available(), "allowed_hosts": load_allowed_hosts(_user_id(request))}


@router.put("/settings")
def put_settings(request: Request, body: SettingsBody):
    _guard_local_only()
    uid = _user_id(request)
    if body.enabled is not None:
        from database import set_setting
        from services.browser_agent.constants import SETTING
        set_setting(SETTING, "true" if body.enabled else "false")
    if body.allowed_hosts is not None:
        from services.browser_agent.runner import save_allowed_hosts
        save_allowed_hosts(uid, body.allowed_hosts)
    return get_settings(request)


@router.post("/stop")
def stop(request: Request, body: StopBody):
    _guard_local_only()
    require_session_access_from_request(body.session_id, request)
    from services.browser_agent.runner import request_stop
    request_stop(body.session_id)
    return {"ok": True}
