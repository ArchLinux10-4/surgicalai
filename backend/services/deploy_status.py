"""deploy_status.py — server-side executor for the check_deploy natural tag.

Lets the model answer "did my deploy go through?" / "why did the build fail?"
in plain chat. Read-only. Uses the same snapshot the side-menu watcher polls
(services.deploy_watch.snapshot) so there is one Vercel client and one Railway
client.

Behavior:
  - Checks every provider the user has connected (Vercel and/or Railway).
  - Reports the latest deployment per provider: status, commit sha when the
    platform exposes it, timestamp, and URL.
  - On a failed deployment, includes the short error-line tail from the snapshot.
  - Neither provider connected -> friendly "connect in Settings" message.

Every function degrades gracefully: this module NEVER raises into the
streaming loop — it always returns a string.
"""
from datetime import datetime, timezone
from typing import Callable, Optional


def _safe_dlog(dlog: Optional[Callable], event: str, **kw) -> None:
    if dlog is None:
        return
    try:
        dlog(event, **kw)
    except Exception:
        pass


def _fmt_epoch_ms(ms) -> str:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC")
    except Exception:
        return str(ms or "?")


def _fmt_created(value) -> str:
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        return _fmt_epoch_ms(value)
    return str(value or "?")


def _error_block(lines) -> str:
    shown = [ln for ln in (lines or []) if ln][:20]
    if not shown:
        return ""
    return "  errors:\n" + "\n".join(f"    {ln}" for ln in shown)


def _vercel_section(user_id: str, dlog: Optional[Callable]) -> Optional[str]:
    from services.deploy_watch.snapshot import snapshot_vercel
    snap = snapshot_vercel(user_id)
    if snap.get("state") == "no_token":
        return None
    if not snap.get("found"):
        state = snap.get("state") or "unknown"
        if state == "no_deployments":
            return "VERCEL: connected, but no deployments found."
        return f"VERCEL: connected, but the status check failed: {snap.get('detail') or state}"
    sha = snap.get("commit_sha") or ""
    msg = snap.get("commit_message") or ""
    url = snap.get("url") or ""
    lines = [
        f"VERCEL — latest deployment ({snap.get('name') or '?'}):",
        f"  status: {snap.get('state')}",
        f"  commit: {sha or 'unknown'}" + (f' — "{msg}"' if msg else ""),
        f"  created: {_fmt_created(snap.get('created_at'))}",
        f"  url: https://{url}" if url else "  url: unknown",
    ]
    block = _error_block(snap.get("error_lines"))
    if block:
        lines.append(block)
    _safe_dlog(dlog, "check_deploy_vercel_latest", user_id=user_id,
               deployment_id=snap.get("deployment_id"), state=snap.get("state"))
    return "\n".join(lines)


def _railway_section(user_id: str, dlog: Optional[Callable]) -> Optional[str]:
    from services.deploy_watch.snapshot import list_railway
    snap = list_railway(user_id)
    if snap.get("state") == "no_token":
        return None
    if not snap.get("found"):
        state = snap.get("state") or "unknown"
        if state == "no_deployments":
            return "RAILWAY: connected, but no projects found."
        return f"RAILWAY: connected, but the status check failed: {snap.get('error') or state}"
    lines = ["RAILWAY — latest deployment per project:"]
    for row in snap.get("projects") or []:
        name = row.get("name") or "?"
        if not row.get("found"):
            lines.append(f"  {name}: no deployments")
            continue
        url = row.get("url") or ""
        lines.append(
            f"  {name}: {row.get('state')} (created {_fmt_created(row.get('created_at'))})"
            + (f" — https://{url}" if url else "")
        )
        block = _error_block(row.get("error_lines"))
        if block:
            lines.append(block)
    _safe_dlog(dlog, "check_deploy_railway_projects_ok", user_id=user_id,
               count=len(snap.get("projects") or []))
    return "\n".join(lines)


def check_deploy_status(user_id: str, args: dict,
                        dlog: Optional[Callable] = None) -> str:
    """Execute one check_deploy request. Always returns a string; never raises.

    args (all optional):
      provider: "vercel" | "railway" | "both" (default "both")
    """
    try:
        provider = str((args or {}).get("provider", "both")).strip().lower()
        if provider not in ("vercel", "railway", "both"):
            _safe_dlog(dlog, "check_deploy_bad_provider",
                       user_id=user_id, provider=provider)
            provider = "both"
        _safe_dlog(dlog, "check_deploy_start",
                   user_id=user_id, provider=provider)

        sections = []
        if provider in ("vercel", "both"):
            section = _vercel_section(user_id, dlog)
            if section:
                sections.append(section)
        if provider in ("railway", "both"):
            section = _railway_section(user_id, dlog)
            if section:
                sections.append(section)

        if not sections:
            _safe_dlog(dlog, "check_deploy_none_connected", user_id=user_id)
            return ("No deploy platform is connected. The user can connect "
                    "Vercel or Railway in Settings to enable deploy status "
                    "checks in chat.")

        result = "\n\n".join(sections)
        _safe_dlog(dlog, "check_deploy_done",
                   user_id=user_id, sections=len(sections),
                   result_len=len(result))
        return result
    except Exception as exc:
        _safe_dlog(dlog, "check_deploy_error", user_id=user_id, error=str(exc))
        return f"[check_deploy failed: {exc}]"
