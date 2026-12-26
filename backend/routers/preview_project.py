"""Project preview routes. Local installs only.

The client sends a session id, an optional file id, and booleans.
The server chooses the command, the folder, and the environment.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from services import preview_project, preview_proposal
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


class StartBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    session_id: str
    file_id: str = ""
    confirm_install: bool = False
    reinstall: bool = False


class StopBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    session_id: str


@router.get("/status")
def project_status(request: Request, session_id: str, file_id: str = ""):
    _guard_local_only()
    require_session_access_from_request(session_id, request)
    return preview_project.status(session_id, _user_id(request), file_id)


@router.post("/start")
def project_start(request: Request, body: StartBody):
    _guard_local_only()
    require_session_access_from_request(body.session_id, request)
    return preview_project.start(
        body.session_id,
        _user_id(request),
        body.file_id or "",
        bool(body.confirm_install),
        bool(body.reinstall),
    )


@router.post("/stop")
def project_stop(request: Request, body: StopBody):
    _guard_local_only()
    require_session_access_from_request(body.session_id, request)
    return preview_project.stop(body.session_id, _user_id(request))


class ProposalBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    session_id: str
    only: list[str] = []
    confirm: bool = False


@router.get("/proposal/status")
def proposal_status(request: Request, session_id: str):
    _guard_local_only()
    require_session_access_from_request(session_id, request)
    return preview_proposal.status(session_id, _user_id(request))


@router.post("/proposal/start")
def proposal_start(request: Request, body: ProposalBody):
    _guard_local_only()
    require_session_access_from_request(body.session_id, request)
    return preview_proposal.start(body.session_id, _user_id(request), body.only, body.confirm)


@router.post("/proposal/files")
def proposal_files(request: Request, body: ProposalBody):
    _guard_local_only()
    require_session_access_from_request(body.session_id, request)
    return preview_proposal.files(body.session_id, body.only)


@router.post("/proposal/stop")
def proposal_stop(request: Request, body: StopBody):
    _guard_local_only()
    require_session_access_from_request(body.session_id, request)
    return preview_proposal.stop(body.session_id, _user_id(request))
