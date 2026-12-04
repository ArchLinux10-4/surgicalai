"""Apply one pipeline smart_result to session_files (build continuation)."""

from __future__ import annotations

from fastapi import HTTPException

from database import get_db_ctx
from models.schemas import SurgicalChange
from services.surgical_editor import apply_changes_to_file


def _find_file_row(session_id: str, filename: str, file_id: str = "") -> dict | None:
    with get_db_ctx() as conn:
        if file_id:
            row = conn.execute(
                "SELECT id, filename, content FROM session_files WHERE id = ? AND session_id = ?",
                (file_id, session_id),
            ).fetchone()
            if row:
                return dict(row) if hasattr(row, "keys") else {
                    "id": row[0], "filename": row[1], "content": row[2],
                }
        row = conn.execute(
            "SELECT id, filename, content FROM session_files WHERE session_id = ? AND filename = ?",
            (session_id, filename),
        ).fetchone()
        if row:
            return dict(row) if hasattr(row, "keys") else {
                "id": row[0], "filename": row[1], "content": row[2],
            }
    return None


def apply_segment_result(session_id: str, parsed: dict, label: str = "Build segment applied") -> dict:
    """Apply edits and new files from one smart_result. Never raises."""
    from routers.session_files import _update_session_file_impl, _upload_session_file_impl

    applied_ids: list[str] = []
    failed: list[dict] = []
    created: list[str] = []

    if not isinstance(parsed, dict):
        return {"applied_ids": applied_ids, "failed": failed, "created": created}

    changes_by_file = parsed.get("changes_by_file") or {}
    if isinstance(changes_by_file, dict):
        for _key, fd in changes_by_file.items():
            if not isinstance(fd, dict):
                continue
            fn = fd.get("filename") or _key
            fid = (fd.get("file_id") or "").strip()
            raw_changes = fd.get("changes") or []
            if not raw_changes:
                continue
            row = _find_file_row(session_id, fn, fid)
            if not row:
                for ch in raw_changes:
                    if isinstance(ch, dict) and ch.get("id"):
                        failed.append({
                            "change_id": ch["id"],
                            "filename": fn,
                            "symbol": _sym_name(ch),
                            "code": "file_missing",
                        })
                continue
            file_id = row["id"]
            file_content = row.get("content") or ""
            surgical: list[SurgicalChange] = []
            for ch in raw_changes:
                if not isinstance(ch, dict):
                    continue
                try:
                    surgical.append(SurgicalChange(**ch))
                except Exception:
                    if ch.get("id"):
                        failed.append({
                            "change_id": ch["id"],
                            "filename": fn,
                            "symbol": _sym_name(ch),
                            "code": "write_failed",
                        })
            if not surgical:
                continue
            try:
                result = apply_changes_to_file(
                    file_path=fn,
                    changes=surgical,
                    change_ids=None,
                    file_content=file_content,
                )
            except Exception as exc:
                for ch in surgical:
                    failed.append({
                        "change_id": ch.id,
                        "filename": fn,
                        "symbol": _sym_name(ch),
                        "code": "write_failed",
                        "detail": str(exc)[:200],
                    })
                continue
            blocked = set()
            for item in result.failed_changes or []:
                cid = item.get("change_id")
                if not cid:
                    continue
                if item.get("already_applied"):
                    applied_ids.append(cid)
                else:
                    blocked.add(cid)
                    failed.append({
                        "change_id": cid,
                        "filename": fn,
                        "symbol": item.get("symbol") or "",
                        "code": item.get("code") or "anchor_not_found",
                    })
            for ch in surgical:
                if ch.id and ch.id not in blocked:
                    applied_ids.append(ch.id)
            modified = result.modified_content or file_content
            if result.applied_count > 0 or applied_ids:
                try:
                    _update_session_file_impl(session_id, file_id, modified, label=label)
                except HTTPException as he:
                    if he.status_code == 409:
                        row2 = _find_file_row(session_id, fn, file_id)
                        if row2:
                            try:
                                result2 = apply_changes_to_file(
                                    file_path=fn,
                                    changes=surgical,
                                    change_ids=None,
                                    file_content=row2.get("content") or "",
                                )
                                modified2 = result2.modified_content or row2.get("content") or ""
                                _update_session_file_impl(session_id, file_id, modified2, label=label)
                            except Exception as exc2:
                                for ch in surgical:
                                    if ch.id:
                                        failed.append({
                                            "change_id": ch.id,
                                            "filename": fn,
                                            "symbol": _sym_name(ch),
                                            "code": "write_failed",
                                            "detail": str(exc2)[:200],
                                        })
                    else:
                        for ch in surgical:
                            if ch.id:
                                failed.append({
                                    "change_id": ch.id,
                                    "filename": fn,
                                    "symbol": _sym_name(ch),
                                    "code": "write_failed",
                                    "detail": str(he.detail)[:200],
                                })

    for item in parsed.get("new_files") or []:
        if not isinstance(item, dict):
            continue
        fn = str(item.get("filename") or "").strip()
        content = str(item.get("content") or "")
        if not fn:
            continue
        lang = str(item.get("language") or "")
        existing = _find_file_row(session_id, fn, "")
        try:
            if existing:
                _update_session_file_impl(
                    session_id, existing["id"], content, label="Created by build",
                )
            else:
                _upload_session_file_impl(session_id, {
                    "filename": fn,
                    "content": content,
                    "language": lang,
                    "origin": "created",
                })
            created.append(fn)
        except HTTPException as he:
            failed.append({
                "change_id": "",
                "filename": fn,
                "symbol": fn,
                "code": "write_failed",
                "detail": str(he.detail)[:200],
            })
        except Exception as exc:
            failed.append({
                "change_id": "",
                "filename": fn,
                "symbol": fn,
                "code": "write_failed",
                "detail": str(exc)[:200],
            })

    if applied_ids:
        from routers.surgical import _mark_recorded
        _mark_recorded(session_id, list(dict.fromkeys(applied_ids)))

    return {"applied_ids": list(dict.fromkeys(applied_ids)), "failed": failed, "created": created}


def _sym_name(ch: dict) -> str:
    sym = ch.get("symbol")
    if isinstance(sym, dict):
        return str(sym.get("name") or sym.get("full_path") or "")
    return str(sym or "")