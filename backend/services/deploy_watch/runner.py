"""Run one watch_deploy call. Yields progress, then one done event. Never raises."""
from __future__ import annotations

import asyncio
import json
import time
from typing import AsyncIterator, Optional

from .notes import ASK_PLAN_STOP_NOTE, NOT_CONNECTED_NOTE, PARTIAL_NOTE, TIMEOUT_NOTE
from .phases import fingerprint, phase_for
from .setup import connected_providers
from .snapshot import snapshot_railway, snapshot_vercel

_POLL_S = {"vercel": 8.0, "railway": 10.0}
_ASK_PLAN_DEADLINE_S = 180.0
_EDIT_DEADLINE_S = 300.0
_LABEL = {"vercel": "Vercel", "railway": "Railway"}


def parse_body(body: str) -> dict:
    text = (body or "").strip()
    try:
        data = json.loads(text) if text else {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    action = str(data.get("action") or "watch").strip().lower()
    if action not in ("status", "watch"):
        action = "watch"
    provider = str(data.get("provider") or "both").strip().lower()
    if provider not in ("vercel", "railway", "both"):
        provider = "both"
    project_id = str(data.get("project_id") or "").strip()
    return {"action": action, "provider": provider, "project_id": project_id}


def _ask_plan(mode: str) -> bool:
    return (mode or "").strip().lower() in ("ask", "plan")


def _selected(provider: str, connected: list) -> list:
    if provider == "both":
        return list(connected)
    return [provider] if provider in connected else []


def _missing(provider: str, connected: list) -> list:
    wanted = ["vercel", "railway"] if provider == "both" else [provider]
    return [name for name in wanted if name not in connected]


def _format_snap(provider: str, snap: dict, phase: str) -> str:
    label = _LABEL[provider]
    if not snap.get("found"):
        state = snap.get("state") or "unknown"
        if state == "no_deployments":
            return f"{label}: connected, no deployments yet."
        detail = snap.get("detail") or snap.get("error") or state
        return f"{label}: could not read the deploy ({detail})."
    lines = [f"{label}: {snap.get('state') or phase}"]
    if snap.get("name"):
        lines.append(f"  project: {snap['name']}")
    url = snap.get("url") or ""
    if url:
        href = url if url.startswith("http") else f"https://{url}"
        lines.append(f"  url: {href}")
    if snap.get("dashboard_url"):
        lines.append(f"  dashboard: {snap['dashboard_url']}")
    errors = [ln for ln in (snap.get("error_lines") or []) if ln][:20]
    if errors:
        lines.append("  errors:")
        lines.extend(f"    {ln}" for ln in errors)
    if phase == "stuck":
        lines.append("  stuck: the same error came back three times.")
    return "\n".join(lines)


def _note(parts: list, mode: str, calls_so_far: int) -> str:
    text = "\n\n".join(p for p in parts if p)
    if _ask_plan(mode) and calls_so_far + 1 >= 3 and text:
        text = text + "\n" + ASK_PLAN_STOP_NOTE
    return text


async def resolve_deploy_watch_call(
    body: str,
    mode: str,
    calls_so_far: int = 0,
    user_id: str = "",
    dlog=None,
    session_id: str = "",
    sleeper=None,
) -> AsyncIterator[dict]:
    """Yield deploy_watch_update events, then one deploy_watch_done."""
    del session_id
    call = parse_body(body)
    connected = connected_providers(user_id)
    selected = _selected(call["provider"], connected)
    missing = _missing(call["provider"], connected)
    pause = sleeper or asyncio.sleep

    def _done(note: str) -> dict:
        if dlog is not None:
            try:
                dlog("deploy_watch_done", user_id=user_id, action=call["action"],
                     provider=call["provider"], note_len=len(note))
            except Exception:
                pass
        return {"type": "deploy_watch_done", "note": note, "counted": True, "run": True}

    if not selected:
        if connected and missing:
            names = " and ".join(_LABEL[name] for name in missing)
            note = (
                f"{names} is not connected. "
                "Connect it in Settings to watch that platform."
            )
        else:
            note = NOT_CONNECTED_NOTE
        yield _done(_note([note], mode, calls_so_far))
        return

    partial = ""
    if missing and call["provider"] == "both":
        partial = PARTIAL_NOTE.format(
            missing=_LABEL[missing[0]],
            connected=_LABEL[selected[0]],
        )

    project_id = call["project_id"] or None

    def _snap(provider: str) -> dict:
        if provider == "vercel":
            return snapshot_vercel(user_id, project_id if len(selected) == 1 else None)
        return snapshot_railway(user_id, project_id if len(selected) == 1 else None)

    if call["action"] == "status":
        parts = [partial]
        for provider in selected:
            snap = _snap(provider)
            parts.append(_format_snap(provider, snap, phase_for(snap.get("state") or "")))
        yield _done(_note(parts, mode, calls_so_far))
        return

    deadline = _ASK_PLAN_DEADLINE_S if _ask_plan(mode) else _EDIT_DEADLINE_S
    started = time.monotonic()
    last = {}
    same = {name: 0 for name in selected}
    fps = {name: "" for name in selected}
    phases = {name: "building" for name in selected}
    while True:
        for provider in selected:
            if phases[provider] in ("ready", "stuck"):
                continue
            snap = _snap(provider)
            phase = phase_for(snap.get("state") or "")
            if phase == "error":
                fp = fingerprint(snap.get("error_lines") or [], snap.get("state") or "error")
                same[provider] = same[provider] + 1 if fp and fp == fps[provider] else 1
                fps[provider] = fp
                if same[provider] >= 3:
                    phase = "stuck"
            phases[provider] = phase
            last[provider] = snap
            summary = f"{_LABEL[provider]}: {snap.get('state') or phase}"
            yield {
                "type": "deploy_watch_update",
                "provider": provider,
                "phase": phase,
                "state": snap.get("state") or "",
                "url": snap.get("url") or "",
                "summary": summary,
            }
        if all(phases[name] in ("ready", "stuck", "error") for name in selected):
            # A single error keeps polling until it repeats or the deadline hits,
            # matching the side menu. Stuck and ready stop that provider.
            if all(phases[name] in ("ready", "stuck") for name in selected):
                break
        if time.monotonic() - started >= deadline:
            break
        wait = min(_POLL_S[name] for name in selected if phases[name] not in ("ready", "stuck"))
        await pause(wait)

    timed_out = time.monotonic() - started >= deadline and any(
        phases[name] not in ("ready", "stuck") for name in selected
    )
    parts = [partial]
    for provider in selected:
        snap = last.get(provider) or {}
        parts.append(_format_snap(provider, snap, phases[provider]))
        if timed_out and phases[provider] not in ("ready", "stuck"):
            parts.append(TIMEOUT_NOTE.format(
                seconds=int(deadline),
                state=snap.get("state") or phases[provider],
            ))
    yield _done(_note(parts, mode, calls_so_far))
