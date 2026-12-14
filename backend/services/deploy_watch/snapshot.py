"""One poll of the latest Vercel or Railway deployment.

Same payloads the side-menu watcher reads from GET /api/deploy-watch/*.
Never raises: a failure comes back as found=False.
"""
from __future__ import annotations

import json
from typing import Optional

import requests as _req

from .setup import user_token

VERCEL_API = "https://api.vercel.com"
RAILWAY_GQL = "https://backboard.railway.com/graphql/v2"

_ERROR_KEYWORDS = (
    "error", "failed", "cannot find", "ts2", "ts4", "ts1",
    "expected", "is not assignable", "module not found",
    "cannot resolve", "type error", "syntax error",
    "exitcode", "exit code",
)

_RAILWAY_QUERY = """
{
  projects {
    edges {
      node {
        id
        name
        deployments(first: 1) {
          edges {
            node {
              id
              status
              createdAt
              staticUrl
            }
          }
        }
      }
    }
  }
}
"""

_RAILWAY_FAILED = ("FAILED", "CRASHED", "ERROR")


def _empty(state: str, **extra) -> dict:
    row = {"found": False, "state": state, "error_lines": []}
    row.update(extra)
    return row


def _parse_events(response: _req.Response) -> list:
    content_type = response.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            raw = response.json()
            if isinstance(raw, list):
                return raw
            return raw.get("events", raw.get("data", []))
        except Exception:
            pass
    events: list = []
    for line in (response.text or "").strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except Exception:
            pass
    return events


def _extract_error_lines(events: list) -> list:
    lines: list = []
    for ev in events:
        payload = ev.get("payload") or {}
        text = (payload.get("text") or ev.get("text") or "").strip()
        if not text:
            continue
        for sub in text.splitlines():
            sub = sub.strip()
            if sub and any(k in sub.lower() for k in _ERROR_KEYWORDS):
                lines.append(sub)
    seen: set = set()
    deduped: list = []
    for ln in lines:
        if ln not in seen:
            seen.add(ln)
            deduped.append(ln)
    return deduped[:80]


def _railway_error_lines(token: str, deployment_id: str) -> list:
    """Short build-log tail when a Railway deploy failed. Never raises."""
    if not deployment_id:
        return []
    try:
        from routers.railway import _Q_BUILD_LOGS, _gql
        data = _gql(token, _Q_BUILD_LOGS, {"deploymentId": deployment_id, "limit": 200})
        lines = []
        for entry in data.get("buildLogs") or []:
            if isinstance(entry, dict) and entry.get("message"):
                text = str(entry["message"]).rstrip()
                if text:
                    lines.append(text)
        interesting = [ln for ln in lines if any(k in ln.lower() for k in _ERROR_KEYWORDS)]
        tail = (interesting or lines)[-20:]
        return tail
    except Exception:
        return []


def snapshot_vercel(user_id: str, project_id: Optional[str] = None) -> dict:
    token = user_token(user_id, "vercel")
    if not token:
        return _empty("no_token")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    params: dict = {"limit": 1}
    if project_id:
        params["projectId"] = project_id
    try:
        res = _req.get(f"{VERCEL_API}/v6/deployments", headers=headers, params=params, timeout=15)
    except Exception as exc:
        return _empty("api_error", detail=str(exc))
    if res.status_code != 200:
        return _empty("api_error", detail=(res.text or "")[:200])
    deployments = (res.json() or {}).get("deployments") or []
    if not deployments:
        return _empty("no_deployments")
    d = deployments[0]
    dep_id = d.get("uid") or d.get("id") or ""
    state = (d.get("state") or d.get("readyState") or "BUILDING").upper()
    meta = d.get("meta") or {}
    result = {
        "found": True,
        "state": state,
        "deployment_id": dep_id,
        "url": d.get("url") or "",
        "created_at": d.get("created"),
        "error_lines": [],
        "dashboard_url": f"https://vercel.com/deployments/{dep_id}" if dep_id else "",
        "name": d.get("name") or "",
        "commit_sha": (meta.get("githubCommitSha") or "")[:10],
        "commit_message": ((meta.get("githubCommitMessage") or "").splitlines() or [""])[0][:100],
    }
    if state in ("ERROR", "FAILED") and dep_id:
        try:
            log_res = _req.get(
                f"{VERCEL_API}/v3/deployments/{dep_id}/events",
                headers=headers,
                params={"limit": 500, "direction": "forward"},
                timeout=20,
            )
            if log_res.status_code == 200:
                result["error_lines"] = _extract_error_lines(_parse_events(log_res))
        except Exception:
            pass
        if not result["error_lines"]:
            try:
                dep_res = _req.get(f"{VERCEL_API}/v13/deployments/{dep_id}", headers=headers, timeout=10)
                if dep_res.status_code == 200:
                    dep_data = dep_res.json() or {}
                    err_msg = dep_data.get("errorMessage") or (dep_data.get("error") or {}).get("message", "")
                    if err_msg:
                        result["error_lines"] = [err_msg]
            except Exception:
                pass
    return result


def _railway_edges(token: str):
    """(edges, error_dict). error_dict is set when the call itself failed."""
    try:
        res = _req.post(
            RAILWAY_GQL,
            json={"query": _RAILWAY_QUERY},
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            timeout=15,
        )
        data = res.json()
    except Exception as exc:
        return [], _empty("api_error", error=str(exc))
    if isinstance(data, dict) and data.get("errors"):
        return [], _empty("api_error", error=str(data["errors"][:1]))
    edges = (((data or {}).get("data") or {}).get("projects") or {}).get("edges") or []
    return edges, None


def snapshot_railway(user_id: str, project_id: Optional[str] = None) -> dict:
    token = user_token(user_id, "railway")
    if not token:
        return _empty("no_token")
    edges, err = _railway_edges(token)
    if err:
        return err
    best = None
    best_ts = ""
    for edge in edges:
        node = edge.get("node") or {}
        pid = node.get("id") or ""
        dep_edges = (node.get("deployments") or {}).get("edges") or []
        if not dep_edges:
            continue
        dep = (dep_edges[0] or {}).get("node") or {}
        if project_id and pid == project_id:
            best = (node, dep)
            break
        ts = dep.get("createdAt") or ""
        if ts > best_ts:
            best_ts = ts
            best = (node, dep)
    if not best:
        return _empty("no_deployments")
    node, dep = best
    status = (dep.get("status") or "BUILDING").upper()
    proj_id = node.get("id") or ""
    dep_id = dep.get("id") or ""
    error_lines = _railway_error_lines(token, dep_id) if status in _RAILWAY_FAILED else []
    return {
        "found": True,
        "state": status,
        "deployment_id": dep_id,
        "url": dep.get("staticUrl") or "",
        "created_at": dep.get("createdAt"),
        "error_lines": error_lines,
        "dashboard_url": f"https://railway.com/project/{proj_id}" if proj_id else "",
        "name": node.get("name") or "",
    }


def list_railway(user_id: str, limit: int = 5) -> dict:
    """Up to `limit` projects, newest deployment each. Used by check_deploy."""
    token = user_token(user_id, "railway")
    if not token:
        return _empty("no_token")
    edges, err = _railway_edges(token)
    if err:
        return err
    rows = []
    for edge in edges[:limit]:
        node = edge.get("node") or {}
        dep_edges = (node.get("deployments") or {}).get("edges") or []
        if not dep_edges:
            rows.append({"name": node.get("name") or "?", "found": False})
            continue
        dep = (dep_edges[0] or {}).get("node") or {}
        status = (dep.get("status") or "?").upper()
        dep_id = dep.get("id") or ""
        rows.append({
            "found": True,
            "name": node.get("name") or "?",
            "state": status,
            "deployment_id": dep_id,
            "url": dep.get("staticUrl") or "",
            "created_at": dep.get("createdAt"),
            "error_lines": _railway_error_lines(token, dep_id) if status in _RAILWAY_FAILED else [],
            "dashboard_url": f"https://railway.com/project/{node.get('id') or ''}",
        })
    if not rows:
        return _empty("no_deployments")
    return {"found": True, "state": "ok", "projects": rows}
