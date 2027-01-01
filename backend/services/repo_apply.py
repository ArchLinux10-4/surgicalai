"""Stage repository files in the chat, then write them to disk on Apply.

Nothing in this module writes to disk except apply_files and the undo
sync, and both compare the file's hash to the hash captured when it was
loaded. A change on disk since then is a conflict, not a silent overwrite.
"""
import hashlib
import os
import uuid
from pathlib import Path

from fastapi import HTTPException

from database import get_db_ctx, _dlog
from services.folder_write import folder_path, read_text as _read_text, write_disk as _write_disk
from services.repositories import get_owned, repository_for_session, resolve_inside


def content_sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _count_symbols(text: str, rel: str) -> int:
    """Symbols the parser finds in a staged file. 0 when it cannot parse.

    Same count the upload and GitHub paths store, so the file list shows
    "N sym" for a file from an open folder too. Never raises: a parse
    failure must not stop a file from being staged.
    """
    try:
        from services.ast_parser import ASTParser
        return len(ASTParser().parse(text, rel).symbols)
    except Exception as exc:
        _dlog("repo_stage_symbol_count_failed", filename=rel, error=str(exc)[:200])
        return 0


def _inspect_disk(repo_path: str, root: str, content: str, base_sha: str) -> tuple[str, str]:
    """Compare chat and disk independently with the last common text.

    A checkout/pull may change only the folder. That does not create a chat
    edit. Conversely a clean Git tree says nothing about an unsaved chat.
    The second value is the observed disk hash (empty for an absent file).
    """
    if not repo_path or not root:
        return "", ""
    staged = content_sha(content)
    try:
        if not os.path.isdir(root):
            return "unavailable", ""
        target = folder_path(root, repo_path)
        if not target.exists():
            if not base_sha:
                return "pending", ""
            return ("removed" if staged == base_sha else "missing"), ""
        if not target.is_file():
            return "unavailable", ""
        # A checkout can replace a small text file with a large artifact.
        # Never read an unbounded file into the metadata or sync path.
        if target.stat().st_size > STAGE_MAX_BYTES:
            return "unavailable", ""
        disk = content_sha(_read_text(target))
    except (HTTPException, OSError, ValueError):
        return "unavailable", ""
    if disk == staged:
        return "applied", disk
    if staged == base_sha:
        return "outdated", disk
    if disk == base_sha:
        return "pending", disk
    return "conflict", disk


def disk_state_for(repo_path: str, root: str, content: str, base_sha: str) -> str:
    return _inspect_disk(repo_path, root, content, base_sha)[0]


def _revision(session_id: str, file_id: str, rel: str, base: str, text: str, disk: str) -> str:
    return content_sha("\0".join((session_id, file_id, rel, base, content_sha(text), disk)))


def refresh_revision(repo, session_id, file_id, rel, base, disk):
    # Distinct from write approvals. Bind both folder identity and observed bytes.
    return content_sha('\0'.join(('refresh', repo['id'], repo['root_path'], session_id,
                                  file_id, rel, base, disk)))


def annotate_disk_state(session_id: str, rows, *, metadata_only: bool = False) -> list:
    """Add disk_state. Drop file content if the caller only wanted metadata."""
    from services.outside_access import disk_target
    repo = repository_for_session(session_id)
    root = (repo or {}).get("root_path") or ""
    out = []
    for row in rows:
        item = dict(row)
        content = item.get("content")
        rel = item.get("repo_path") or ""
        outside = item.get("outside_path") or ""
        if outside:
            target = disk_target(session_id, item)
            state, disk = ("unavailable", "")
            if target:
                state, disk = _inspect_disk(target[1], target[0], content or "", item.get("base_sha") or "")
            item["disk_state"] = state
            if state in ("pending", "conflict", "missing") and item.get("id"):
                item["disk_revision"] = _revision(
                    session_id, item["id"], outside, item.get("base_sha") or "", content or "", disk)
        elif rel and root and rel == item.get('filename'):
            base = item.get("base_sha") or ""
            state, disk = _inspect_disk(rel, root, content or "", base)
            item["disk_state"] = state
            if state == 'outdated' and item.get('id'):
                item['disk_revision'] = refresh_revision(repo, session_id, item['id'], rel, base, disk)
            if state in ("pending", "conflict", "missing") and item.get("id"):
                item["disk_revision"] = _revision(session_id, item["id"], rel, base, content or "", disk)
        else:
            item["disk_state"] = "unavailable" if rel else None
        if metadata_only:
            item.pop('content', None)
        out.append(item)
    return out


def _language(filename: str) -> str:
    from routers.session_files import _get_language
    return _get_language(filename)


_PLAN_SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".surgicalai_backups",
    "dist", "build", ".next", "venv", ".venv", "target",
}

STAGE_MAX_BYTES = 1_000_000


def _planned_rel(root: str, filename: str, include_oversize: bool = False) -> str | None:
    """A file under root for this plan step, or None when it is not there.

    An exact relative path wins. A bare name is used only when exactly one
    file in the folder has that name. The walk skips dependency and build
    directories and stops after a few thousand names so a huge folder cannot
    stall the request.
    """
    rel = (filename or "").replace("\\", "/").strip().lstrip("/")
    if not rel or any(part == ".." for part in rel.split("/")):
        return None
    try:
        target = resolve_inside(root, rel)
    except HTTPException:
        return None
    if target.is_file():
        return rel
    if "/" in rel:
        return None
    found: list[str] = []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in _PLAN_SKIP_DIRS and not d.startswith(".")
        ]
        for name in filenames:
            seen += 1
            if seen > 8000:
                return found[0] if len(found) == 1 else None
            if name != rel:
                continue
            full = os.path.join(dirpath, name)
            try:
                if os.path.isfile(full) and (
                    include_oversize or os.path.getsize(full) <= STAGE_MAX_BYTES
                ):
                    found.append(os.path.relpath(full, root))
            except OSError:
                continue
            if len(found) > 1:
                return None
    return found[0] if len(found) == 1 else None


def oversize_planned_file(root: str, filename: str) -> int:
    """Byte size when a plan step names a file that exists but is over the cap, else 0."""
    rel = _planned_rel(root, filename, include_oversize=True)
    if not rel:
        return 0
    try:
        size = resolve_inside(root, rel).stat().st_size
    except (HTTPException, OSError):
        return 0
    return size if size > STAGE_MAX_BYTES else 0


def stage_planned_files(session_id: str, user_id: str, repo: dict, filenames: list) -> list:
    """Copy planned files from the open folder into the chat. Does not write disk."""
    root = (repo or {}).get("root_path") or ""
    repo_id = (repo or {}).get("id") or ""
    if not root or not repo_id:
        return []
    out = []
    seen = set()
    for raw in filenames or []:
        name = str(raw or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        rel = _planned_rel(root, name)
        if not rel:
            continue
        try:
            row = stage_path(session_id, user_id, repo_id, rel)
        except HTTPException as exc:
            _dlog(
                "plan_file_stage_skipped",
                session_id=session_id,
                requested=name,
                status=exc.status_code,
                detail=str(exc.detail)[:120],
            )
            continue
        out.append({
            "requested": name,
            "filename": row.get("filename") or rel,
            "content": row.get("content") or "",
            "id": row.get("id") or "",
            "file_type": row.get("file_type") or "code",
        })
    return out


def stage_path(session_id: str, user_id: str, repo_id: str, rel_path: str) -> dict:
    """Copy one repository file into session_files. Does not write to disk."""
    repo = get_owned(user_id, repo_id)
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")
    if (repository_for_session(session_id) or {}).get("id") != repo_id:
        raise HTTPException(status_code=409, detail="This chat is not linked to that folder")
    root = repo["root_path"]
    target = folder_path(root, rel_path)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    rel = str(target.relative_to(os.path.realpath(root))).replace(os.sep, "/")
    size = target.stat().st_size
    if size > STAGE_MAX_BYTES:
        raise HTTPException(status_code=413, detail="File is over 1MB")
    try:
        text = _read_text(target)
    except (OSError, ValueError):
        raise HTTPException(status_code=409, detail="Cannot safely load this file as UTF-8 text")
    sha = content_sha(text)
    language = _language(rel)
    lines = len(text.splitlines())
    symbol_count = _count_symbols(text, rel)
    with get_db_ctx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute('SELECT 1 FROM chat_sessions s JOIN repositories r ON r.id = s.repository_id '
                              'WHERE s.id = ? AND r.id = ? AND r.root_path = ? AND r.removed_at IS NULL',
                              (session_id, repo_id, root)).fetchone()
        try:
            same = active and folder_path(root, rel) == target and content_sha(_read_text(target)) == sha
        except (OSError, ValueError):
            same = False
        if not same:
            raise HTTPException(status_code=409, detail="Folder changed while loading; retry")
        existing = conn.execute(
            "SELECT id, edited, content, repo_path, base_sha, lines, symbol_count "
            "FROM session_files WHERE session_id = ? AND filename = ?",
            (session_id, rel),
        ).fetchone()
        if existing:
            file_id = existing["id"]
            kept = existing["content"] or ""
            base = existing["base_sha"] or ""
            # The edited flag is historical, not a dirty bit. New files can
            # have unsaved content with edited=0. Don't replace either side of
            # a divergence just because an agent read the file again.
            if existing['repo_path'] != rel:
                raise HTTPException(status_code=409, detail="A different chat file already uses this path")
            if (kept != text and content_sha(kept) != base) or (existing['edited'] and kept == text and base == sha):
                return {
                    "id": file_id,
                    "filename": rel,
                    "kept_edits": True,
                    "content": kept,
                    "base_sha": base,
                }
            updated = conn.execute(
                """UPDATE session_files
                   SET content = ?, language = ?, lines = ?, symbol_count = ?,
                       repo_path = ?, base_sha = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND session_id = ? AND content = ? AND COALESCE(base_sha, '') = ?""",
                (text, language, lines, symbol_count, rel, sha, file_id, session_id, kept, base),
            )
            if not updated.rowcount:
                raise HTTPException(status_code=409, detail="Chat changed while reading the file; retry")
            if kept != text:
                from routers.session_files import _snapshot_version
                _snapshot_version(conn, session_id, file_id, kept, existing["lines"], existing["symbol_count"],
                                  label="Before folder reload")
        else:
            file_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO session_files
                   (id, session_id, filename, content, language, lines, symbol_count,
                    file_type, origin, repo_path, base_sha, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'code', 'uploaded', ?, ?, CURRENT_TIMESTAMP)""",
                (file_id, session_id, rel, text, language, lines, symbol_count, rel, sha),
            )
        conn.commit()
    _dlog("repo_file_staged", session_id=session_id, filename=rel)
    return {"id": file_id, "filename": rel, "kept_edits": False, "content": text, "base_sha": sha}


def _save_snapshot(session_id: str, repo: dict, item: dict, disk: str, *,
                   auto: bool = False, already_matches: bool = False) -> dict:
    """Reserve the exact chat revision before publishing. Folder mode is SQLite-only.

    The conditional UPDATE acquires the writer lock. Do not commit the new
    baseline until disk publication and readback succeed. Closing the context
    rolls it back on failure. A crash after publication is safe to reconcile:
    matching chat and disk content always reads as applied.
    """
    text = item["content"] or ""
    if item.get("outside_path"):
        return _save_outside_snapshot(session_id, item, disk, already_matches=already_matches)
    with get_db_ctx() as conn:
        result = conn.execute(
            """UPDATE session_files SET base_sha = ?, updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND session_id = ? AND repo_path = ? AND content = ?
               AND COALESCE(base_sha, '') = ? AND EXISTS (
                   SELECT 1 FROM chat_sessions s JOIN repositories r ON r.id = s.repository_id
                   WHERE s.id = session_files.session_id AND r.id = ? AND r.root_path = ?
                   AND r.removed_at IS NULL AND (? = 0 OR r.auto_apply = 1))""",
            (content_sha(text), item["id"], session_id, item["repo_path"], text,
             item["base_sha"] or "", repo["id"], repo["root_path"], int(auto)),
        )
        if result.rowcount != 1:
            return {"ok": False, "reason": "retry"}
        if already_matches:
            if disk_state_for(item["repo_path"], repo["root_path"], text, item["base_sha"]) != "applied":
                return {"ok": False, "reason": "retry"}
        else:
            written = _write_disk(repo["root_path"], item["repo_path"], text, disk)
            if not written.get("ok"):
                return written
        conn.commit()
        return {"ok": True}


def _save_outside_snapshot(session_id: str, item: dict, disk: str, *, already_matches: bool) -> dict:
    """Save a file outside the folder, then record it as the common base.

    The write may wait on the macOS password prompt, so no database lock is
    held across it. A crash in between reads as applied: disk matches chat.
    """
    from services import outside_access
    text = item["content"] or ""
    where = (item["id"], session_id, item["outside_path"], text, item["base_sha"] or "")
    match = ("id = ? AND session_id = ? AND outside_path = ? AND content = ? "
             "AND COALESCE(base_sha, '') = ?")
    with get_db_ctx() as conn:
        if not conn.execute(f"SELECT 1 FROM session_files WHERE {match}", where).fetchone():
            return {"ok": False, "reason": "retry"}
    target = outside_access.disk_target(session_id, item)
    if not target:
        return {"ok": False, "reason": "unavailable"}
    if already_matches:
        if disk_state_for(target[1], target[0], text, item["base_sha"]) != "applied":
            return {"ok": False, "reason": "retry"}
    else:
        written = outside_access.save_to_disk(target, text, disk)
        if not written.get("ok"):
            return written
    with get_db_ctx() as conn:
        conn.execute(
            f"UPDATE session_files SET base_sha = ?, updated_at = CURRENT_TIMESTAMP WHERE {match}",
            (content_sha(text), *where),
        )
        conn.commit()
    return {"ok": True}


def apply_files(session_id: str, user_id: str, file_ids, force: bool = False, revision: str = "", *,
                revisions: dict | None = None, auto_sha: str | None = None) -> dict:
    if force and (not file_ids or len(file_ids) != 1 or not revision):
        raise HTTPException(status_code=400, detail="Review one file before replacing it")
    from services import outside_access
    with get_db_ctx() as conn:
        rows = conn.execute(
            """SELECT id, filename, content, repo_path, base_sha, outside_path
               FROM session_files WHERE session_id = ?""",
            (session_id,),
        ).fetchall()
    wanted = set(file_ids or [])
    # Outside files save without a folder; anything else still needs one.
    any_outside = any(row["outside_path"] and row["id"] in wanted for row in rows)
    repo = repository_for_session(session_id)
    if not repo or repo.get("missing"):
        if not any_outside:
            raise HTTPException(status_code=404, detail="This chat has no open folder")
        repo = None
    if repo and repo.get("user_id") and user_id and repo["user_id"] != user_id:
        raise HTTPException(status_code=403, detail="Not your repository")
    root = (repo or {}).get("root_path") or ""
    applied, conflicts, skipped = [], [], []
    for unknown in wanted - {row["id"] for row in rows}:
        skipped.append({"id": unknown, "filename": "", "reason": "not_found"})
    for row in rows:
        item = dict(row)
        if file_ids is not None and item["id"] not in wanted:
            continue
        rel = item.get("repo_path") or ""
        outside = item.get("outside_path") or ""
        text, base = item.get("content") or "", item.get("base_sha") or ""
        if outside:
            # Never written without the user pressing Save.
            if auto_sha is not None:
                skipped.append({"id": item["id"], "filename": item["filename"], "reason": "review_required"})
                continue
            target = outside_access.disk_target(session_id, item)
            if not target:
                skipped.append({"id": item["id"], "filename": item["filename"], "reason": "unavailable"})
                continue
            state, disk = _inspect_disk(target[1], target[0], text, base)
            key, shown = outside, item["filename"]
        else:
            if not rel or not root:
                skipped.append({"id": item["id"], "filename": item["filename"], "reason": "not_in_repo"})
                continue
            if rel != item['filename']:
                skipped.append({'id': item['id'], 'filename': item['filename'], 'reason': 'unavailable'})
                continue
            state, disk = _inspect_disk(rel, root, text, base)
            key, shown = rel, rel
        if state in ("applied", "outdated", "removed", "unavailable"):
            skipped.append({"id": item["id"], "filename": item["filename"], "reason": state})
            continue
        # Confirmation applies to this exact pair, not to the whole session or
        # a different file revision that appeared while the dialog was open.
        observed = _revision(session_id, item["id"], key, base, text, disk)
        stale = ((revisions is not None and revisions.get(item["id"]) != observed)
                 or (auto_sha is not None and auto_sha != content_sha(text)))
        if stale or (force and revision != observed) or (not force and state != "pending"):
            conflicts.append({"id": item["id"], "filename": item["filename"], "repo_path": shown,
                              "reason": "retry" if force or stale else ("missing" if state == "missing" else "drift"),
                              "revision": observed})
            continue
        result = _save_snapshot(session_id, repo, item, disk, auto=auto_sha is not None)
        if not result.get("ok"):
            conflicts.append({
                "id": item["id"],
                "filename": item["filename"],
                "repo_path": shown,
                "reason": result.get("reason") or "conflict",
            })
            continue
        applied.append({"id": item["id"], "filename": item["filename"], "repo_path": shown})
    _dlog("repo_apply", session_id=session_id, applied=len(applied), conflicts=len(conflicts))
    if applied and repo:
        try:
            from services.semantic_index import notify_repo_files_changed
            notify_repo_files_changed(repo=repo, session_id=session_id, user_id=user_id)
        except Exception:
            pass
    return {"applied": applied, "conflicts": conflicts, "skipped": skipped}


def bind_created_file(session_id: str, file_id: str, filename: str) -> str | None:
    """Give an AI-created file a repo_path so Apply writes it to the open folder.

    New-file cards upload with origin "created". Without a repo_path, apply_files
    skips the row as not_in_repo and the file never reaches disk. Returns the
    relative path, or None when the chat has no open folder or the path is unsafe.
    An existing repo_path (a staged file) is never overwritten.
    """
    repo = repository_for_session(session_id)
    from services.outside_access import is_outside_name
    if is_outside_name((filename or "").strip()):
        return _bind_outside_file(session_id, file_id, filename.strip(),
                                  (repo or {}).get("root_path") or "")
    if not repo or repo.get("missing"):
        return None
    root = repo["root_path"]
    rel = (filename or "").replace("\\", "/").strip()
    # Relative names only: an absolute name is never silently re-rooted into the folder.
    if not rel or rel.startswith(("/", "~")) or os.path.isabs(rel) or any(part == ".." for part in rel.split("/")):
        return None
    try:
        target = folder_path(root, rel)
    except HTTPException:
        return None
    if target.exists() and not target.is_file():
        return None
    rel = str(target.relative_to(os.path.realpath(root))).replace(os.sep, "/")
    # Creation has no common ancestor with an existing file. Never adopt a
    # colliding file as the baseline for an automatic overwrite.
    base_sha = ""
    with get_db_ctx() as conn:
        bound = conn.execute(
            "UPDATE session_files SET repo_path = ?, base_sha = ? "
            "WHERE id = ? AND session_id = ? AND (repo_path IS NULL OR repo_path = '')",
            (rel, base_sha, file_id, session_id),
        )
        conn.commit()
        if bound.rowcount != 1:
            return None
    _dlog("repo_created_file_bound", session_id=session_id, filename=rel, existed=target.exists())
    return rel


def _bind_outside_file(session_id: str, file_id: str, filename: str, root: str) -> str | None:
    """Give an approved new file outside the folder its save location."""
    from services import outside_access
    path = outside_access.canonical(filename, root)
    if (not path or not outside_access.enabled(force=True) or outside_access.eligible(path)
            or outside_access.is_system_path(path) or not outside_access.covered(session_id, path, filename)):
        return None
    with get_db_ctx() as conn:
        bound = conn.execute(
            "UPDATE session_files SET outside_path = ?, base_sha = '' WHERE id = ? AND session_id = ? "
            "AND COALESCE(repo_path, '') = '' AND COALESCE(outside_path, '') = ''",
            (path, file_id, session_id),
        )
        conn.commit()
        if bound.rowcount != 1:
            return None
    _dlog("outside_created_file_bound", session_id=session_id, filename=filename)
    return filename


def maybe_auto_apply(session_id: str, file_id: str, expected_sha: str | None = None) -> dict:
    """Write one staged file when the repository has auto-apply on. Never raises."""
    try:
        repo = repository_for_session(session_id)
        if not repo or not repo.get("auto_apply") or repo.get("missing"):
            return {"ran": False}
        result = apply_files(session_id, repo.get("user_id") or "", [file_id], force=False, auto_sha=expected_sha)
        return {"ran": True, **result}
    except Exception as exc:
        _dlog("repo_auto_apply_failed", session_id=session_id, error=str(exc)[:200])
        return {"ran": False, "error": str(exc)[:200]}


def sync_undo_to_disk(session_id: str, file_id: str, replaced_content: str, restored_sha: str | None = None) -> str:
    """Write the restored chat copy to disk only when disk still has the copy we replaced.

    A staged edit that was never applied leaves disk on the older text, so
    undo must not touch it. An applied edit matches disk, so undo moves disk
    back with the same backup helper as Apply.
    """
    try:
        from services import outside_access
        repo = repository_for_session(session_id)
        if repo and repo.get("missing"):
            repo = None
        with get_db_ctx() as conn:
            row = conn.execute(
                "SELECT id, filename, content, repo_path, base_sha, outside_path FROM session_files "
                "WHERE id = ? AND session_id = ?",
                (file_id, session_id),
            ).fetchone()
        if not row:
            return "skipped"
        item = dict(row)
        target = outside_access.disk_target(session_id, item, (repo or {}).get("root_path") or "")
        if not target:
            return "skipped"
        restored = item.get("content") or ""
        if restored_sha is not None and content_sha(restored) != restored_sha:
            return "conflict"
        state, disk_sha = _inspect_disk(target[1], target[0], restored, item["base_sha"])
        if state == "applied":
            if disk_sha != item["base_sha"]:
                _save_snapshot(session_id, repo, item, disk_sha, already_matches=True)
            return "skipped"
        if state in ("removed", "missing", "unavailable"):
            return "skipped"
        if state != "pending" or disk_sha != content_sha(replaced_content or ""):
            return "conflict"
        if not _save_snapshot(session_id, repo, item, disk_sha).get("ok"):
            return "conflict"
        if item.get("outside_path"):
            return "written"
        try:
            from services.semantic_index import notify_repo_files_changed
            notify_repo_files_changed(repo=repo, session_id=session_id,
                                      user_id=repo.get("user_id") or "")
        except Exception:
            pass
        return "written"
    except Exception:
        return "skipped"
