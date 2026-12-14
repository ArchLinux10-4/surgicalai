"""Unified deploy-watch — poll Vercel and Railway deployment status."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Request

from services.deploy_watch.snapshot import snapshot_railway, snapshot_vercel

router = APIRouter()

_PUBLIC = (
    "found", "state", "deployment_id", "url", "created_at",
    "error_lines", "dashboard_url", "detail", "error",
)


def _uid(request: Request) -> str:
    uid = getattr(request.state, "user_id", None)
    if not uid:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return uid


def _public(row: dict) -> dict:
    return {key: row[key] for key in _PUBLIC if key in row}


@router.get("/vercel")
def watch_vercel(request: Request, project_id: Optional[str] = None):
    """Return the latest Vercel deployment state; include error lines if failed."""
    return _public(snapshot_vercel(_uid(request), project_id))


@router.get("/railway")
def watch_railway(request: Request, project_id: Optional[str] = None):
    """Return latest Railway deployment status."""
    return _public(snapshot_railway(_uid(request), project_id))
