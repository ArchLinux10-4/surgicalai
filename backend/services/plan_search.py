"""Owner-scoped plan list, search, and lookup.

Plans outlive the chat that created them, so every query LEFT JOINs
chat_sessions and treats a missing chat row as an orphan. The owner is
session_plans.user_id, falling back to the live chat's user_id. Callers
pass the authenticated user id; never a client- or model-supplied one.
"""
from __future__ import annotations

import os
import re

from database import get_db_ctx
from services.plan_hits import link_title, one_line
from services.plan_artifact import (
    display_title,
    latest_plan_run,
    plan_run_phase,
    serialize_plan_task,
)

_OWNER = "COALESCE(NULLIF(sp.user_id, ''), cs.user_id, '') = ?"
_FROM = "FROM session_plans sp LEFT JOIN chat_sessions cs ON cs.id = sp.session_id "
_FENCE = re.compile(r"```[\s\S]*?```")
_PLAN_LINK = re.compile(
    r"\]\(#plan/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\)"
)
_FENCE_OPEN = re.compile(r"```implementation_plan\b", re.I)


def _like(term: str) -> str:
    esc = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "%" + esc + "%"


def _terms(q: str) -> list[str]:
    return [t for t in (q or "").lower().split() if t][:6]


def build_list_query(user_id: str, q: str = "", limit: int = 20, offset: int = 0):
    """SQL + params for the owner's plans. No literal % or extra ? markers."""
    limit = max(1, min(int(limit or 20), 50))
    offset = max(0, int(offset or 0))
    where = [_OWNER]
    params: list = [user_id]
    for term in _terms(q):
        where.append(
            "(LOWER(sp.title) LIKE ? ESCAPE '\\' OR LOWER(sp.markdown) LIKE ? ESCAPE '\\')"
        )
        pattern = _like(term)
        params.extend([pattern, pattern])
    sql = (
        "SELECT sp.id, sp.session_id, sp.title, sp.markdown, sp.version, "
        "sp.created_at, sp.updated_at, sp.chat_title, "
        "cs.id AS live_id, cs.title AS live_title "
        + _FROM
        + "WHERE " + " AND ".join(where)
        + " ORDER BY sp.updated_at DESC LIMIT ? OFFSET ?"
    )
    params.extend([limit, offset])
    return sql, params


def _chat_label(row: dict) -> tuple[str, bool]:
    live_id = row.get("live_id")
    orphaned = not live_id
    if orphaned:
        label = (row.get("chat_title") or "").strip()
    else:
        label = (row.get("live_title") or row.get("chat_title") or "").strip()
    return label, orphaned


def _snippet(markdown: str, terms: list[str]) -> str:
    body = _FENCE.sub(" ", markdown or "")
    body = re.sub(r"\s+", " ", body).strip()
    if not body:
        return ""
    low = body.lower()
    idx = -1
    for term in terms:
        found = low.find(term)
        if found >= 0 and (idx < 0 or found < idx):
            idx = found
    if idx < 0:
        cut = body[:160]
        return cut + ("…" if len(body) > 160 else "")
    start = max(0, idx - 40)
    end = min(len(body), start + 160)
    snip = body[start:end].strip()
    if start > 0:
        snip = "…" + snip
    if end < len(body):
        snip += "…"
    return snip


def _progress(session_id: str) -> dict:
    latest = latest_plan_run(session_id) if session_id else None
    tasks = (latest or {}).get("tasks") or []
    phase = (latest or {}).get("phase") or (plan_run_phase(tasks) if tasks else "idle")
    done = sum(1 for t in tasks if (t.get("status") or "") == "done")
    return {
        "run_id": (latest or {}).get("run_id"),
        "phase": phase or "idle",
        "task_total": len(tasks),
        "task_done": done,
        "tasks": tasks,
    }


def _row_summary(row: dict, terms: list[str]) -> dict:
    chat_title, orphaned = _chat_label(row)
    progress = _progress(row.get("session_id") or "")
    return {
        "id": row.get("id"),
        "session_id": row.get("session_id"),
        "title": display_title(row),
        "chat_title": chat_title,
        "orphaned": orphaned,
        "version": row.get("version") or 1,
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "phase": progress["phase"],
        "task_total": progress["task_total"],
        "task_done": progress["task_done"],
        "snippet": _snippet(row.get("markdown") or "", terms),
    }


def list_user_plans(user_id: str, q: str = "", limit: int = 20, offset: int = 0) -> list[dict]:
    if not user_id:
        return []
    sql, params = build_list_query(user_id, q, limit, offset)
    terms = _terms(q)
    with get_db_ctx() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    summaries = [_row_summary(r, terms) for r in rows]
    if terms:
        def _rank(item: dict) -> int:
            title = (item.get("title") or "").lower()
            return 0 if any(t in title for t in terms) else 1
        summaries.sort(key=_rank)
    return summaries


def get_owned_plan(user_id: str, plan_id: str) -> dict | None:
    """The plan if this user owns it. None for missing and for other owners."""
    if not user_id or not plan_id:
        return None
    sql = (
        "SELECT sp.id, sp.session_id, sp.user_id, sp.title, sp.markdown, sp.version, "
        "sp.created_at, sp.updated_at, sp.chat_title, sp.repository_id, "
        "cs.id AS live_id, cs.title AS live_title "
        + _FROM
        + "WHERE sp.id = ? AND " + _OWNER
    )
    with get_db_ctx() as conn:
        row = conn.execute(sql, (plan_id, user_id)).fetchone()
    if not row:
        return None
    data = dict(row)
    chat_title, orphaned = _chat_label(data)
    data["title"] = display_title(data)
    data["chat_title"] = chat_title
    data["orphaned"] = orphaned
    return data


def user_has_plans(user_id: str) -> bool:
    if not user_id:
        return False
    sql = "SELECT 1 " + _FROM + "WHERE " + _OWNER + " LIMIT 1"
    with get_db_ctx() as conn:
        return conn.execute(sql, (user_id,)).fetchone() is not None


def missing_plan_files(session_id: str, tasks: list, orphaned: bool) -> list[str]:
    """Filenames the live chat does not have attached. Empty for orphans.

    Advisory only: an open folder can still supply the file at build time.
    """
    if orphaned or not session_id:
        return []
    with get_db_ctx() as conn:
        rows = conn.execute(
            "SELECT filename FROM session_files WHERE session_id = ?",
            (session_id,),
        ).fetchall()
    attached = {os.path.basename((r["filename"] or "")) for r in rows}
    missing: list[str] = []
    seen: set[str] = set()
    for task in tasks or []:
        if (task.get("kind") or "") == "create":
            continue
        filename = (task.get("filename") or "").strip()
        if not filename or filename in seen:
            continue
        seen.add(filename)
        if os.path.basename(filename) not in attached:
            missing.append(filename)
    return missing


def plan_folder(user_id: str, repo_id: str | None) -> dict:
    """The folder a plan was written for, and whether it can be reopened now.

    Available means the repository is still opened by this user (not removed)
    and its directory still exists. Hosted installs have no local folders.
    """
    none = {"repository_id": "", "repository_name": "", "repository_available": False}
    repo_id = (repo_id or "").strip()
    if not user_id or not repo_id:
        return none
    import database
    if database.USE_POSTGRES:
        return none
    from services.repositories import get_owned
    repo = get_owned(user_id, repo_id, include_removed=True)
    if not repo:
        return {**none, "repository_id": repo_id}
    root = repo.get("root_path") or ""
    available = not repo.get("removed_at") and bool(root) and os.path.isdir(root)
    return {
        "repository_id": repo_id,
        "repository_name": repo.get("name") or "",
        "repository_available": available,
    }


def plan_detail(user_id: str, plan_id: str) -> dict | None:
    plan = get_owned_plan(user_id, plan_id)
    if not plan:
        return None
    progress = _progress(plan.get("session_id") or "")
    tasks = [serialize_plan_task(t) for t in progress["tasks"]]
    return {
        **plan_folder(user_id, plan.get("repository_id")),
        "plan_id": plan["id"],
        "session_id": plan.get("session_id"),
        "chat_title": plan.get("chat_title") or "",
        "orphaned": bool(plan.get("orphaned")),
        "run_id": progress["run_id"],
        "phase": progress["phase"],
        "tasks": tasks,
        "markdown": plan.get("markdown") or "",
        "title": plan.get("title") or "Plan",
        "version": plan.get("version") or 1,
        "missing_files": missing_plan_files(
            plan.get("session_id") or "",
            progress["tasks"],
            bool(plan.get("orphaned")),
        ),
    }


_PHASE_TEXT = {
    "idle": "no steps saved",
    "ready": "not built yet",
    "implementing": "building now",
    "blocked": "build stopped with blocked steps",
    "complete": "build finished",
}
_MAX_STATUS_STEPS = 40


def build_status_text(progress: dict) -> str:
    """Build state and per-step status for a read result. Empty with no steps."""
    tasks = progress.get("tasks") or []
    if not tasks:
        return ""
    counts: dict[str, int] = {}
    for t in tasks:
        key = (t.get("status") or "pending")
        counts[key] = counts.get(key, 0) + 1
    tally = ", ".join(f"{n} {k}" for k, n in sorted(counts.items()))
    phase = progress.get("phase") or "idle"
    lines = [f"Build status: {_PHASE_TEXT.get(phase, phase)} ({tally})."]
    for i, t in enumerate(tasks[:_MAX_STATUS_STEPS], 1):
        target = one_line(t.get("filename"))
        if t.get("symbol"):
            target = f"{target} · {one_line(t.get('symbol'))}" if target else one_line(t.get("symbol"))
        detail = one_line(t.get("detail") or t.get("title"))[:200]
        note = one_line(t.get("result_summary"))[:160]
        line = f"{i}. [{t.get('status') or 'pending'}] {target or 'step'}"
        if detail:
            line += f" — {detail}"
        if note and (t.get("status") or "") in ("error", "blocked", "cancelled"):
            line += f" (result: {note})"
        lines.append(line)
    if len(tasks) > _MAX_STATUS_STEPS:
        lines.append(f"… {len(tasks) - _MAX_STATUS_STEPS} more steps")
    return "\n".join(lines)


def execute_plans_request(user_id: str, payload: dict) -> str:
    """Text the model sees. Unknown or foreign ids say 'No such plan'."""
    if not user_id:
        return "No such plan."
    action = str((payload or {}).get("action") or "search").strip().lower()
    if action == "read":
        plan = get_owned_plan(user_id, str((payload or {}).get("plan_id") or ""))
        if not plan:
            return "No such plan."
        md = plan.get("markdown") or ""
        status = build_status_text(_progress(plan.get("session_id") or ""))
        head = f"[{link_title(plan.get('title'))}](#plan/{plan['id']})\n\n"
        return head + (status + "\n\n" if status else "") + md
    query = "" if action == "list" else str((payload or {}).get("query") or "")
    rows = list_user_plans(user_id, query, limit=10)
    if not rows:
        return "No plans matched."
    lines = []
    for row in rows[:10]:
        chat = "chat deleted" if row.get("orphaned") else f'chat "{one_line(row.get("chat_title"), "Chat")}"'
        lines.append(
            f"- [{link_title(row.get('title'))}](#plan/{row['id']}) · {chat} · "
            f"updated {row.get('updated_at') or ''} · {row.get('task_done') or 0}/{row.get('task_total') or 0} steps done"
        )
    return "\n".join(lines)


def is_plan_lookup_reply(text: str) -> bool:
    """A reply that points at an existing plan and does not write a new one."""
    body = text or ""
    if _FENCE_OPEN.search(body):
        return False
    return _PLAN_LINK.search(body) is not None
