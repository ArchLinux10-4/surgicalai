"""Apply one pipeline smart_result to session_files (build continuation)."""

from __future__ import annotations

from fastapi import HTTPException

from database import get_db_ctx
from models.schemas import SurgicalChange
from services.surgical_editor import apply_changes_to_file


def _find_file_row(session_id: str, filename: str, file_id: str = "") -> dict | None:
    # A supplied ID is an assertion, not a hint. Never redirect a stale
    # proposal to another file, even a new row reusing the same pathname.
    with get_db_ctx() as conn:
        row = conn.execute(
            "SELECT id, filename, content, repo_path FROM session_files WHERE session_id = ? AND filename = ?",
            (session_id, filename),
        ).fetchone()
    if not row:
        return None
    item = dict(row) if hasattr(row, 'keys') else dict(zip(('id', 'filename', 'content', 'repo_path'), row))
    if (file_id and item['id'] != file_id) or (item.get('repo_path') and item['repo_path'] != filename):
        return None
    return item


def _account_result(result, surgical, filename: str) -> tuple[list[str], list[dict]]:
    """Split one apply_changes_to_file result into ok ids and failures."""
    ok: list[str] = []
    failed: list[dict] = []
    blocked = set()
    for item in result.failed_changes or []:
        cid = item.get("change_id")
        if not cid:
            continue
        if item.get("already_applied"):
            ok.append(cid)
        else:
            blocked.add(cid)
            failed.append({
                "change_id": cid,
                "filename": filename,
                "symbol": item.get("symbol") or "",
                "code": item.get("code") or "anchor_not_found",
            })
    for ch in surgical:
        if ch.id and ch.id not in blocked:
            ok.append(ch.id)
    return ok, failed


def apply_segment_result(session_id: str, parsed: dict, label: str = "Build segment applied",
                         *, verified: dict[str, str] | None = None) -> dict:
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
                    session_id=session_id, source="build_apply",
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

            file_ok, file_failed = _account_result(result, surgical, fn)
            failed.extend(file_failed)
            modified = result.modified_content or file_content

            if verified and fn in verified and verified[fn] != modified:
                for ch in surgical:
                    failed.append({"change_id": ch.id, "filename": fn, "symbol": _sym_name(ch),
                                   "code": "verification_stale"})
                continue
            if result.applied_count > 0:
                from services.write_gate import check_write
                held = check_write(fn, file_content, modified)
                if held:
                    for ch in surgical:
                        if ch.id and ch.id in file_ok:
                            failed.append({
                                "change_id": ch.id, "filename": fn,
                                "symbol": _sym_name(ch),
                                "code": "syntax_check_failed", "detail": held[:300],
                            })
                    continue
                try:
                    from services.repo_apply import content_sha
                    guard = {"expected_sha": content_sha(file_content)} if row.get("repo_path") else {}
                    _update_session_file_impl(session_id, file_id, modified, label=label, **guard)
                    applied_ids.extend(file_ok)
                except HTTPException as he:
                    # Do not silently rebase an old proposal onto a reloaded folder file.
                    if he.status_code == 409 and not row.get("repo_path") and not (verified and fn in verified):
                        row2 = _find_file_row(session_id, fn, file_id)
                        if row2:
                            try:
                                result2 = apply_changes_to_file(
                                    file_path=fn,
                                    changes=surgical,
                                    change_ids=None,
                                    file_content=row2.get("content") or "",
                                    session_id=session_id, source="build_apply",
                                )
                                ok2, fail2 = _account_result(result2, surgical, fn)
                                # Drop the provisional failure list for this file's
                                # non-already ids; replace with the retry outcome.
                                failed = [
                                    f for f in failed
                                    if not (
                                        f.get("filename") == fn
                                        and f.get("change_id") in {c.id for c in surgical}
                                        and f.get("code") != "already_applied"
                                    )
                                ]
                                failed.extend(fail2)
                                if result2.applied_count > 0:
                                    modified2 = (
                                        result2.modified_content
                                        or row2.get("content")
                                        or ""
                                    )
                                    held2 = check_write(
                                        fn, row2.get("content") or "", modified2,
                                    )
                                    if held2:
                                        for ch in surgical:
                                            if ch.id:
                                                failed.append({
                                                    "change_id": ch.id, "filename": fn,
                                                    "symbol": _sym_name(ch),
                                                    "code": "syntax_check_failed",
                                                    "detail": held2[:300],
                                                })
                                    else:
                                        _update_session_file_impl(
                                            session_id, file_id, modified2, label=label,
                                        )
                                        applied_ids.extend(ok2)
                                else:
                                    # Nothing newly applied; already_applied still counts.
                                    applied_ids.extend(
                                        cid for cid in ok2
                                        if any(
                                            (item.get("change_id") == cid and item.get("already_applied"))
                                            for item in (result2.failed_changes or [])
                                        )
                                    )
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
                            if ch.id and ch.id in file_ok:
                                failed.append({
                                    "change_id": ch.id,
                                    "filename": fn,
                                    "symbol": _sym_name(ch),
                                    "code": "write_failed",
                                    "detail": str(he.detail)[:200],
                                })
            else:
                # No new content applied; still record already_applied as applied.
                applied_ids.extend(file_ok)

    for item in parsed.get("new_files") or []:
        if not isinstance(item, dict):
            continue
        fn = str(item.get("filename") or "").strip()
        content = str(item.get("content") or "")
        if not fn:
            continue
        if verified and fn in verified and verified[fn] != content:
            failed.append({"change_id": "", "filename": fn, "symbol": fn,
                           "code": "verification_stale"})
            continue
        lang = str(item.get("language") or "")
        existing = _find_file_row(session_id, fn, "")
        if verified is not None and existing:
            # A supervised creation was checked against absence. Never turn
            # it into an overwrite of a file added while checking.
            failed.append({"change_id": "", "filename": fn, "symbol": fn,
                           "code": "verification_stale"})
            continue
        from services.write_gate import check_write
        held = check_write(fn, existing["content"] if existing else None, content)
        if held:
            failed.append({
                "change_id": "", "filename": fn, "symbol": fn,
                "code": "syntax_check_failed", "detail": held[:300],
            })
            continue
        try:
            if existing and existing.get("repo_path"):
                if existing["content"] != content:
                    raise HTTPException(status_code=409, detail="Already in folder chat; use an edit, not a create")
            elif existing:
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


def _sym_name(ch) -> str:
    if isinstance(ch, dict):
        sym = ch.get("symbol")
    else:
        sym = getattr(ch, "symbol", None)
    if isinstance(sym, dict):
        return str(sym.get("name") or sym.get("full_path") or "")
    if hasattr(sym, "name"):
        return str(getattr(sym, "name", "") or getattr(sym, "full_path", "") or "")
    return str(sym or "")
