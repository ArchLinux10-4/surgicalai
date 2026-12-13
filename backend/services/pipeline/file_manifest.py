"""services.pipeline.file_manifest: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

import hashlib as _hashlib
from .common import (
    _dlog,
)

# ─────────────────────────────────────────────────────────────────────────────
# FILE MANIFEST — tracks which files Claude has already seen per session.
# DB-backed so it survives across chat turns.  Each file is hashed so we can
# detect new files, unchanged files, and modified files.  The classification
# is injected into the file context so Claude knows "this screenshot is new,
# but that code file was already discussed 3 turns ago."
# ─────────────────────────────────────────────────────────────────────────────

def _file_content_hash(content: str) -> str:
    """Fast, stable hash of file content for change detection."""
    return _hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()[:16]


def _ensure_file_manifest_table():
    """Create session_file_manifest table if it doesn't exist. Idempotent.

    Also backfills `ever_full_shown` on tables created before this column
    existed (bug fix, session 71737af0): the manifest previously only
    tracked byte-identity ("unchanged") across turns, never whether the
    model had ever actually been shown the file's full content (Tier 1) as
    opposed to a lean filename+line-count listing (Tier 2). A file that
    sat in Tier 2 for its entire life still got badged "UNCHANGED —
    already reviewed", and the steering note told the model not to
    re-request/re-analyze it — even though the model had never seen a
    single line of it. `ever_full_shown` closes that gap.
    """
    try:
        from database import get_db_connection
        conn = get_db_connection()
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS session_file_manifest (
                    session_id    TEXT NOT NULL,
                    filename      TEXT NOT NULL,
                    content_hash  TEXT NOT NULL,
                    first_seen_turn INTEGER NOT NULL DEFAULT 0,
                    last_seen_turn  INTEGER NOT NULL DEFAULT 0,
                    ever_full_shown INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (session_id, filename)
                )
            """)
            conn.commit()
            try:
                conn.execute(
                    "ALTER TABLE session_file_manifest "
                    "ADD COLUMN ever_full_shown INTEGER NOT NULL DEFAULT 0"
                )
                conn.commit()
            except Exception:
                # Column already exists (SQLite/Postgres both raise here) —
                # expected on every call after the first successful ALTER.
                pass
        finally:
            conn.close()
    except Exception:
        pass  # Table creation failure is non-fatal — falls back to "all files unknown"


def _mark_files_full_shown(session_id: str, filenames) -> None:
    """Persist that `filenames` had their FULL content shown to the model
    this turn (Tier 1), so future turns know not to badge them as
    "already reviewed" purely off a lean-index listing. Best-effort:
    failures here must never break the response (matches the same
    non-fatal pattern as `_ensure_file_manifest_table`/`_classify_session_files`).
    """
    if not session_id or not filenames:
        return
    try:
        from database import get_db_connection
        conn = get_db_connection()
        try:
            placeholders = ",".join(["?"] * len(filenames))
            conn.execute(
                f"UPDATE session_file_manifest SET ever_full_shown = 1 "
                f"WHERE session_id = ? AND filename IN ({placeholders})",
                (session_id, *filenames),
            )
            conn.commit()
        finally:
            conn.close()
        _dlog("file_manifest_full_shown_marked",
              session_id=session_id, count=len(filenames))
    except Exception as e:
        _dlog("file_manifest_full_shown_error", session_id=session_id, error=str(e))


# File status constants used in context annotations
_FILE_NEW      = "new"       # First time this file appears in this session


_FILE_MODIFIED = "modified"  # File existed before but content changed


_FILE_UNCHANGED = "unchanged" # File existed before with same content


_FILE_LISTED_ONLY = "listed_only"  # Byte-unchanged, but full content has


                                     # NEVER been shown to the model (Tier 2
                                     # lean-index only) — must NOT be badged
                                     # "already reviewed". Bug fix, session
                                     # 71737af0: previously any UNCHANGED file
                                     # got the "already reviewed" claim purely
                                     # from content-hash history, even if it
                                     # had sat in the lean index (filename +
                                     # line count only) for its entire life.


def _humanize_elapsed(timestamp_val) -> str:
    """
    Convert a DB timestamp (str or datetime, any format SQLite/Postgres
    hands back) into a short human string like "6h ago", "3d ago", "just now".
    Never raises — returns "" on any parse failure so callers can safely
    fall back to the old turn-count-only wording.
    """
    if not timestamp_val:
        return ""
    try:
        from datetime import datetime, timezone
        if isinstance(timestamp_val, datetime):
            dt = timestamp_val
        else:
            s = str(timestamp_val).strip()
            # Normalize common formats: "YYYY-MM-DD HH:MM:SS[.ffffff]" (SQLite)
            # and ISO-8601 with/without "Z"/offset (Postgres / asyncpg).
            s = s.replace("Z", "+00:00")
            if "T" not in s and " " in s:
                s = s.replace(" ", "T", 1)
            dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        delta_s = (now - dt).total_seconds()
        if delta_s < 0:
            delta_s = 0
        if delta_s < 60:
            return "just now"
        if delta_s < 3600:
            return f"{int(delta_s // 60)}m ago"
        if delta_s < 86400:
            return f"{int(delta_s // 3600)}h ago"
        days = int(delta_s // 86400)
        if days < 30:
            return f"{days}d ago"
        months = int(days // 30)
        if months < 12:
            return f"{months}mo ago"
        return f"{int(months // 12)}y ago"
    except Exception:
        return ""


def _classify_session_files(session_id: str, session_files: list,
                            conversation_history: list,
                            persist: bool = True) -> dict:
    """
    Compare current session_files against the DB manifest.

    Returns {filename: {"status": "new"|"modified"|"unchanged",
                        "first_seen_turn": int, "detail": str}}

    Updates the manifest in-place so the next turn sees current state.
    Pass persist=False to classify without writing (context-usage meter).
    """
    if not session_id:
        # No session tracking possible — treat everything as unknown
        return {}

    current_turn = max(len(conversation_history) // 2, 0)  # ~1 turn per user+assistant pair

    _ensure_file_manifest_table()

    # ── Load existing manifest from DB ──
    existing = {}  # {filename: (content_hash, first_seen_turn, last_seen_turn, ever_full_shown)}
    try:
        from database import get_db_connection
        conn = get_db_connection()
        try:
            rows = conn.execute(
                "SELECT filename, content_hash, first_seen_turn, last_seen_turn, ever_full_shown "
                "FROM session_file_manifest WHERE session_id = ?",
                (session_id,)
            ).fetchall()
            for row in rows:
                existing[row[0]] = (row[1], row[2], row[3], row[4] or 0)
        finally:
            conn.close()
    except Exception as e:
        _dlog("file_manifest_read_error", session_id=session_id, error=str(e))
        return {}

    # ── Classify each file ──
    result = {}
    # (session_id, filename, content_hash, first_seen_turn, last_seen_turn, ever_full_shown)
    upserts = []

    for sf in session_files:
        fname = sf["filename"]
        content = sf.get("content", "")
        c_hash = _file_content_hash(content)
        # Wall-clock timestamp for this file's row, straight from the DB —
        # used so Claude sees real elapsed time ("6h ago"), not just a turn
        # number, when a file/screenshot is old but still attached.
        _elapsed = _humanize_elapsed(sf.get("updated_at") or sf.get("created_at"))

        if fname in existing:
            old_hash, first_turn, _, ever_shown = existing[fname]
            if c_hash == old_hash:
                status = _FILE_UNCHANGED
                detail = f"present since turn {first_turn}, no changes"
            else:
                status = _FILE_MODIFIED
                detail = f"first seen turn {first_turn}, content changed this turn"
                # Content changed under our feet — a stale "full content
                # already shown" claim from before the edit is no longer
                # trustworthy, so require a fresh Tier-1 render to re-earn it.
                ever_shown = 0
            upserts.append((session_id, fname, c_hash, first_turn, current_turn, ever_shown))
            result[fname] = {"status": status, "first_seen_turn": first_turn, "detail": detail,
                              "elapsed": _elapsed, "ever_full_shown": bool(ever_shown)}
        else:
            status = _FILE_NEW
            detail = "added this turn"
            upserts.append((session_id, fname, c_hash, current_turn, current_turn, 0))
            result[fname] = {"status": status, "first_seen_turn": current_turn, "detail": detail,
                              "elapsed": _elapsed, "ever_full_shown": False}

    # ── Persist updated manifest ──
    if persist:
        try:
            from database import get_db_connection
            conn = get_db_connection()
            try:
                for row in upserts:
                    # Upsert: INSERT OR REPLACE for SQLite, ON CONFLICT for Postgres.
                    # ever_full_shown (row[5]) is carried forward explicitly on both
                    # paths — it must NOT be reset to 0 on every turn, only ever
                    # advanced to 1 by `_mark_files_full_shown` when Tier 1 actually
                    # renders the file's full content.
                    try:
                        conn.execute(
                            """INSERT INTO session_file_manifest
                               (session_id, filename, content_hash, first_seen_turn, last_seen_turn, ever_full_shown)
                               VALUES (?, ?, ?, ?, ?, ?)
                               ON CONFLICT (session_id, filename)
                               DO UPDATE SET content_hash = ?, last_seen_turn = ?, ever_full_shown = ?""",
                            (row[0], row[1], row[2], row[3], row[4], row[5], row[2], row[4], row[5])
                        )
                    except Exception:
                        # Fallback: try INSERT OR REPLACE (SQLite)
                        conn.execute(
                            """INSERT OR REPLACE INTO session_file_manifest
                               (session_id, filename, content_hash, first_seen_turn, last_seen_turn, ever_full_shown)
                               VALUES (?, ?, ?, ?, ?, ?)""",
                            row
                        )
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            _dlog("file_manifest_write_error", session_id=session_id, error=str(e))

    _dlog("file_manifest_classified",
          session_id=session_id,
          current_turn=current_turn,
          persist=persist,
          classifications={fn: cl["status"] for fn, cl in result.items()},
          # Bug fix, session 71737af0: surfaces which UNCHANGED/MODIFIED
          # files never actually had their full content shown to the model
          # (still lean-index-only) — the exact condition that produced a
          # false "already reviewed" badge and blocked the model from
          # re-requesting a file it had never seen.
          never_shown_count=sum(
              1 for cl in result.values()
              if cl["status"] in (_FILE_UNCHANGED, _FILE_MODIFIED) and not cl["ever_full_shown"]
          ))

    return result


def _file_status_badge(status: str, elapsed: str = "") -> str:
    """
    Human-readable badge for file status in context.

    `elapsed` (e.g. "6h ago", "3d ago") is the real wall-clock age of the
    file's DB row — optional so existing/dead call sites that don't pass it
    keep working unchanged (backward-compatible default "").
    """
    if status == _FILE_NEW:
        return "🆕 NEW"
    elif status == _FILE_MODIFIED:
        # elapsed is already a full phrase, e.g. "6h ago" / "just now"
        return f"✏️ MODIFIED {elapsed}" if elapsed else "✏️ MODIFIED since last turn"
    elif status == _FILE_UNCHANGED:
        return (
            f"📎 UNCHANGED — first seen {elapsed}, already reviewed"
            if elapsed else "📎 UNCHANGED from previous turn"
        )
    elif status == _FILE_LISTED_ONLY:
        # Bug fix, session 71737af0: this file's bytes haven't changed since
        # first upload, but its full content has NEVER actually been shown to
        # the model (lean-index only, every turn). Must not claim "already
        # reviewed" — that false claim is what stopped the model from ever
        # emitting <file_request> for it.
        return (
            f"📋 LISTED — first seen {elapsed}, NOT yet loaded"
            if elapsed else "📋 LISTED — NOT yet loaded"
        )
    return ""
