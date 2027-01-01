"""One answer to "what is proposed, what is applied, what is saved".

Every edit card in a chat is read together with the chat copy of each file and
the open folder. The status bar, the cards, the proposal preview, folder refresh
and the agent all read this, so they cannot disagree.

Each change answers two questions.

* Where is it? Read from the files: not applied, applied, saved, already there,
  edited since, no longer fits, cannot tell.
* Is it still wanted? Current, replaced by a newer request that changes the same
  lines, not included (it came with something that was replaced), or removed by
  the user.

Only a change that is current and not applied is offered to apply.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import uuid
from dataclasses import dataclass, field

from debug_events import emit as _dlog

PREFIXES = ("__NATURAL_AND_RESULT__:", "__SURGICAL_RESULT__:")
# Messages the app writes for a button press. They repair or finish the request
# already in progress, so they never set anything aside.
RETRY_PREFIXES = (
    "QA failed for ",
    "Retry the edit that was not applied:",
    "Retry this step:",
    "Retry the remaining plan steps.",
)
APPLICABLE = ("ready", "blocked")
DONE = ("applied", "saved", "in_file", "edited")
SET_ASIDE = ("not_included", "removed")
_CONTEXT = 2
_DISTINCT_CHARS = 20
_LABEL_CHARS = 80


class ChangeSetError(Exception):
    """A request that must not run. ``items`` names what stopped it."""

    def __init__(self, message: str, items: list | None = None):
        super().__init__(message)
        self.items = items or []


@dataclass
class Item:
    id: str
    kind: str  # "edit" or "new"
    message_id: str
    seq: int
    at: str
    request: int
    label: str
    path: str
    file_id: str = ""
    change: dict = field(default_factory=dict)
    content: str = ""
    language: str = ""
    summary: str = ""
    where: str = "not_applied"
    intent: str = "current"
    by_label: str = ""
    forced: bool = False
    status: str = "ready"
    resolution: str = ""


# -- Reading text ------------------------------------------------------------

def _lines(text: str) -> list:
    return [line.rstrip() for line in (text or "").replace("\r\n", "\n").split("\n")]


def _hay(text: str) -> str:
    return "\n" + "\n".join(_lines(text)) + "\n"


def _needle(lines: list) -> str:
    return "\n" + "\n".join(lines) + "\n"


def _code(change: dict) -> tuple:
    old = (change.get("original_code") or "").rstrip("\n")
    new = (change.get("new_code") or "").rstrip("\n")
    return (_lines(old) if old else []), (_lines(new) if new else [])


def _ops(change: dict) -> list:
    """(find, replace) pairs of a compound change. Empty for a single edit."""
    raw = change.get("operations") or []
    if len(raw) < 2:
        return []
    from types import SimpleNamespace
    from services.surgical_editor import normalized_operations
    pairs = []
    for op in normalized_operations(SimpleNamespace(operations=list(raw))):
        find = op.get("find", "") if isinstance(op, dict) else getattr(op, "find", "")
        replace = op.get("replace", "") if isinstance(op, dict) else getattr(op, "replace", "")
        if find and find != replace:
            pairs.append((find, replace))
    return pairs


def _hunks(old: list, new: list) -> list:
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    return [(a1, a2, b1, b2) for tag, a1, a2, b1, b2 in matcher.get_opcodes() if tag != "equal"]


def _sides(has_old: bool, has_new: bool, old: str, new: str) -> str:
    if has_old and has_new:
        if old.strip("\n") in new:
            return "present"
        if new.strip("\n") in old:
            return "absent"
        return "unknown"
    if has_new:
        return "present"
    if has_old:
        return "absent"
    return "diverged"


def _unit(hay: str, old: list, new: list) -> str:
    has_old = bool(old) and _needle(old) in hay
    has_new = bool(new) and _needle(new) in hay
    if not old:
        return "present" if has_new else "absent"
    if not new:
        return "absent" if has_old else "present"
    return _sides(has_old, has_new, _needle(old), _needle(new))


def _distinct(hay: str, lines: list) -> bool:
    """The lines are long enough to identify and occur exactly once."""
    if len("".join(lines).strip()) < _DISTINCT_CHARS:
        return False
    needle = _needle(lines)
    first = hay.find(needle)
    return first >= 0 and hay.find(needle, first + 1) < 0


def presence(text: str, change: dict) -> str:
    """``present``, ``absent``, ``diverged`` or ``unknown`` for one change in ``text``."""
    pairs = _ops(change)
    states = []
    if pairs:
        for find, replace in pairs:
            has_old, has_new = find in text, bool(replace) and replace in text
            if not replace:
                states.append("absent" if has_old else "present")
            else:
                states.append(_sides(has_old, has_new, find, replace))
    else:
        old, new = _code(change)
        if not old and not new:
            return "absent"
        hay = _hay(text)
        for a1, a2, b1, b2 in _hunks(old, new):
            state = _unit(hay, old[max(0, a1 - _CONTEXT):a2 + _CONTEXT], new[max(0, b1 - _CONTEXT):b2 + _CONTEXT])
            if state == "diverged":
                # A neighbouring line changed. The edited lines themselves still tell.
                if _distinct(hay, new[b1:b2]):
                    state = "present"
                elif _distinct(hay, old[a1:a2]):
                    state = "absent"
            states.append(state)
        if not states:
            return "present"
    found = set(states)
    if found <= {"present"}:
        return "present"
    if found <= {"absent"}:
        return "absent"
    if "unknown" in found and (found <= {"unknown", "present"} or found <= {"unknown", "absent"}):
        return "unknown"
    return "diverged"


def _find(lines: list, seq: list) -> int:
    if not seq:
        return -1
    first = seq[0]
    for i in range(len(lines) - len(seq) + 1):
        if lines[i] == first and lines[i:i + len(seq)] == seq:
            return i
    return -1


def _spans(text: str, change: dict):
    """Changed line ranges located in ``text``, or None when any cannot be found."""
    old, new = _code(change)
    if not old and not new:
        return None
    lines = _lines(text)
    spans = []
    for a1, a2, b1, b2 in _hunks(old, new):
        start = -1
        for seq, lead, width in (
            (old[max(0, a1 - _CONTEXT):a2 + _CONTEXT], a1 - max(0, a1 - _CONTEXT), a2 - a1),
            (new[max(0, b1 - _CONTEXT):b2 + _CONTEXT], b1 - max(0, b1 - _CONTEXT), b2 - b1),
            (old[a1:a2], 0, a2 - a1),
            (new[b1:b2], 0, b2 - b1),
        ):
            at = _find(lines, seq) if seq else -1
            if at >= 0:
                start = at + lead
                spans.append((start, start + max(width, 1)))
                break
        if start < 0:
            return None
    return spans


def _original_spans(change: dict) -> list:
    old, new = _code(change)
    base = int((change.get("symbol") or {}).get("start_line") or 1)
    return [(base + a1, base + max(a2, a1 + 1)) for a1, a2, _b1, _b2 in _hunks(old, new)]


def _symbol(item: Item) -> str:
    sym = item.change.get("symbol") or {}
    return str(sym.get("full_path") or sym.get("name") or "")


def _collides(a: Item, b: Item, text: str) -> bool:
    """Two changes to one file touch the same lines."""
    if a.kind == "new" or b.kind == "new":
        return True
    first, second = _spans(text, a.change), _spans(text, b.change)
    if first is None or second is None:
        first, second = _original_spans(a.change), _original_spans(b.change)
    if not first or not second:
        return _symbol(a) == _symbol(b)
    return any(s1 < e2 and s2 < e1 for s1, e1 in first for s2, e2 in second)


# -- Storage -----------------------------------------------------------------

def ensure(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS proposal_overrides (session_id TEXT NOT NULL, change_id TEXT NOT NULL, "
        "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (session_id, change_id))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS change_receipts (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, "
        "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, made_by TEXT DEFAULT 'user', "
        "files TEXT NOT NULL, undone INTEGER NOT NULL DEFAULT 0)"
    )


def _is_real(change: dict) -> bool:
    lines = str(change.get("diff") or "").split("\n")
    return any((line.startswith("+") and not line.startswith("+++"))
               or (line.startswith("-") and not line.startswith("---")) for line in lines)


def _request_label(content: str) -> str:
    from services.edit_intent import strip_attachment_hint
    body = strip_attachment_hint(content).split("<!--")[0].strip()
    first = body.split("\n")[0] if body else ""
    return first[:_LABEL_CHARS - 1] + "…" if len(first) > _LABEL_CHARS else first


def _message_rows(session_id: str) -> list:
    from database import USE_POSTGRES, get_db_ctx
    order = "created_at ASC" if USE_POSTGRES else "created_at ASC, rowid ASC"
    with get_db_ctx() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT id, role, content, metadata, created_at FROM chat_messages "
            f"WHERE session_id = ? AND role IN ('user', 'assistant') ORDER BY {order}",
            (session_id,),
        ).fetchall()]


def _result_of(content: str):
    prefix = next((p for p in PREFIXES if content.startswith(p)), None)
    if not prefix:
        return None
    try:
        data = json.loads(content[len(prefix):])
        if prefix == PREFIXES[0]:
            data = data["result"]
    except (ValueError, TypeError, KeyError):
        return None
    return data if isinstance(data, dict) else None


def _items(session_id: str) -> list:
    """Every proposed change in the chat, oldest first."""
    items: list = []
    seen: set = set()
    request, label = 0, ""
    for row in _message_rows(session_id):
        content = str(row.get("content") or "")
        if row.get("role") == "user":
            try:
                steered = bool(json.loads(row.get("metadata") or "{}").get("steered"))
            except (ValueError, TypeError, AttributeError):
                steered = False
            if not steered and not content.startswith(RETRY_PREFIXES):
                request += 1
                label = _request_label(content)
            continue
        data = _result_of(content)
        if data is None:
            continue
        common = dict(message_id=str(row.get("id") or ""), at=str(row.get("created_at") or ""),
                      request=request, label=label)
        groups = data.get("changes_by_file")
        for key, group in (groups.items() if isinstance(groups, dict) else []):
            if not isinstance(group, dict):
                continue
            path = str(group.get("filename") or key)
            for change in group.get("changes") or []:
                if not isinstance(change, dict) or not change.get("id") or not _is_real(change):
                    continue
                cid = str(change["id"])
                if cid in seen:
                    continue
                seen.add(cid)
                items.append(Item(id=cid, kind="edit", seq=len(items), path=path,
                                  file_id=str(group.get("file_id") or ""), change=change,
                                  summary=str(change.get("description") or "")[:200], **common))
        for created in data.get("new_files") or []:
            if not isinstance(created, dict) or not created.get("filename") or not isinstance(created.get("content"), str):
                continue
            name = str(created["filename"])
            cid = "new:" + hashlib.sha256(f"{name}\0{created['content']}".encode()).hexdigest()[:20]
            if cid in seen:
                continue
            seen.add(cid)
            items.append(Item(id=cid, kind="new", seq=len(items), path=name, content=created["content"],
                              language=str(created.get("language") or ""),
                              summary=str(created.get("summary") or "")[:200], **common))
    return items


def session_rows(session_id: str) -> list:
    from database import get_db_ctx
    from services.repo_apply import annotate_disk_state
    with get_db_ctx() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, filename, content, repo_path, base_sha, outside_path FROM session_files WHERE session_id = ?",
            (session_id,),
        ).fetchall()]
    return annotate_disk_state(session_id, rows)


class _Files:
    """Chat copies and folder copies, read once per evaluation."""

    def __init__(self, session_id: str):
        from services.repo_apply import repository_for_session
        self.session_id = session_id
        self.rows = session_rows(session_id)
        repo = repository_for_session(session_id)
        self.root = "" if not repo or repo.get("missing") else (repo.get("root_path") or "")
        self.by_id = {r["id"]: r for r in self.rows}
        self.by_name: dict = {}
        for row in self.rows:
            self.by_name.setdefault(row["filename"], row)
            if row.get("repo_path"):
                self.by_name[row["repo_path"]] = row
        self._disk: dict = {}

    def row(self, item: Item):
        return self.by_id.get(item.file_id) or self.by_name.get(item.path)

    def text(self, item: Item) -> str:
        row = self.row(item)
        return (row or {}).get("content") or ""

    def disk(self, row):
        """On-disk text for a chat file that saves somewhere, else None."""
        from services.outside_access import disk_target
        where = disk_target(self.session_id, row or {}, self.root)
        if not where:
            return None
        if where not in self._disk:
            from services.folder_write import folder_path, read_text
            try:
                target = folder_path(*where)
                self._disk[where] = read_text(target) if target.is_file() else None
            except Exception:
                self._disk[where] = None
        return self._disk[where]


def _records(session_id: str) -> tuple:
    from database import get_db_ctx
    from services import change_resolutions as cr
    with get_db_ctx() as conn:
        cr.ensure(conn)
        ensure(conn)
        conn.execute("CREATE TABLE IF NOT EXISTS applied_changes (session_id TEXT NOT NULL, change_id TEXT NOT NULL, "
                     "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (session_id, change_id))")
        applied = {r[0] for r in conn.execute(
            "SELECT change_id FROM applied_changes WHERE session_id = ?", (session_id,)).fetchall()}
        resolved = {r[0]: r[1] for r in conn.execute(
            "SELECT change_id, state FROM change_resolutions WHERE session_id = ?", (session_id,)).fetchall()}
        overrides = [(str(r[1]), str(r[0])) for r in conn.execute(
            "SELECT change_id, created_at FROM proposal_overrides WHERE session_id = ?", (session_id,)).fetchall()]
        conn.commit()
    return applied, resolved, overrides


# -- Evaluation --------------------------------------------------------------

def _where(item: Item, files: _Files, recorded: bool) -> str:
    row = files.row(item)
    if item.kind == "new":
        disk = files.disk(row)
        if disk == item.content:
            return "saved"
        if row is not None:
            return "applied" if row.get("content") == item.content else "edited"
        return "not_applied"
    if row is None:
        if recorded:
            return "applied"
        return "no_file" if item.file_id else "not_applied"
    old, new = _code(item.change)
    if not old and not new and not _ops(item.change):
        return "applied" if recorded else "not_applied"
    state = presence(row.get("content") or "", item.change)
    disk = files.disk(row)
    on_disk = disk is not None and presence(disk, item.change) == "present"
    if state == "present":
        if on_disk:
            return "saved"
        return "applied" if recorded else "in_file"
    if state == "absent":
        return "in_file" if on_disk else "not_applied"
    if state == "unknown":
        return "applied" if recorded else "unknown"
    return "edited" if recorded else "no_fit"


def _replace_older(newer: list, live: list, files: _Files, taken: dict) -> None:
    """``newer`` supersedes the unapplied changes it overlaps."""
    for new in newer:
        for old in live:
            if old is new or old.path != new.path or old.intent != "current" or old.where in DONE:
                continue
            if old in newer or not _collides(old, new, files.text(new)):
                continue
            old.intent, old.by_label = "replaced", new.label
            if old.request != new.request:
                taken[old.request] = new.label


def evaluate(session_id: str) -> tuple:
    """``(items, files)`` with every item's ``where``, ``intent`` and ``status`` filled in."""
    if not session_id:
        return [], None
    items = _items(session_id)
    files = _Files(session_id)
    if not items:
        return [], files
    applied, resolved, overrides = _records(session_id)
    for item in items:
        recorded = item.id in applied
        item.where = _where(item, files, recorded)
        item.resolution = resolved.get(item.id, "")
        if item.resolution == "already_applied" and item.where not in DONE:
            item.where = "in_file"

    events: list = []
    cards: dict = {}
    for item in items:
        cards.setdefault(item.message_id, []).append(item)
    for group in cards.values():
        events.append((group[0].at, group[0].seq, group, False))
    by_id = {i.id: i for i in items}
    for at, change_id in overrides:
        if change_id in by_id:
            events.append((at, len(items), [by_id[change_id]], True))

    live: list = []
    taken: dict = {}
    for _at, _seq, group, override in sorted(events, key=lambda e: (e[0], e[1])):
        if override:
            item = group[0]
            item.intent, item.forced, item.by_label = "current", True, ""
            _replace_older(group, live, files, taken)
            continue
        _replace_older(group, live, files, taken)
        live.extend(group)

    for item in items:
        if item.resolution in ("skipped", "dismissed"):
            item.intent = "removed"
        elif item.resolution == "superseded":
            item.intent = "replaced"
        elif item.intent == "current" and not item.forced and item.where not in DONE and item.request in taken:
            item.intent, item.by_label = "not_included", taken[item.request]

        if item.where in DONE:
            item.status = item.where
        elif item.intent != "current":
            item.status = item.intent
        elif item.where == "not_applied":
            blocked = (item.change.get("qa_result") or {}).get("verdict") == "blocked"
            item.status = "blocked" if blocked else "ready"
        else:
            item.status = item.where
    return items, files


def _reason(item: Item) -> str:
    if item.status == "replaced":
        if item.resolution == "superseded":
            return "Inside another applied change"
        return f"Replaced by your later request: {item.by_label}" if item.by_label else "Replaced by a newer version"
    if item.status == "not_included":
        return f"Came with \"{item.label}\", which you replaced"
    return {
        "removed": "You removed it",
        "no_fit": "The file changed since this was written",
        "unknown": "The same code appears twice, so it cannot be told apart",
        "no_file": "The file is no longer in this chat",
        "edited": "Applied, then edited since",
        "in_file": "Already in your file",
        "blocked": "QA flagged a problem",
    }.get(item.status, "")


def _public(item: Item, files: _Files) -> dict:
    row = files.row(item) if item.kind == "edit" else files.by_name.get(item.path)
    diff = str(item.change.get("diff") or "").split("\n")
    symbol = item.change.get("symbol") or {}
    qa = item.change.get("qa_result") or {}
    out = {
        "id": item.id, "kind": item.kind, "message_id": item.message_id,
        "request": item.request, "request_label": item.label,
        "file": item.path, "file_id": (row or {}).get("id") or item.file_id,
        "symbol": symbol.get("name") or symbol.get("full_path") or "",
        "status": item.status, "reason": _reason(item), "summary": item.summary,
        "added": (item.content.count("\n") + 1) if item.kind == "new"
        else sum(1 for l in diff if l.startswith("+") and not l.startswith("+++")),
        "removed": sum(1 for l in diff if l.startswith("-") and not l.startswith("---")),
        "qa_score": qa.get("qa_score"),
    }
    return out


def _sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _unsaved(items: list, files: _Files) -> list:
    out = []
    for row in files.rows:
        if row.get("disk_state") not in ("pending", "conflict", "missing"):
            continue
        ids = [i.id for i in items if i.where in ("applied", "edited") and (files.row(i) or {}).get("id") == row["id"]]
        if ids:
            out.append({"file_id": row["id"], "file": row["filename"], "state": row.get("disk_state"), "change_ids": ids})
    return out


def _revision(items: list, files: _Files) -> str:
    return _sha(json.dumps([sorted((i.id, i.status) for i in items),
                            sorted((r["id"], _sha(r.get("content") or "")) for r in (files.rows if files else []))]))


def snapshot(session_id: str) -> dict:
    """What the screen and the agent show."""
    items, files = evaluate(session_id)
    if not items:
        return {"revision": "", "changes": [], "unsaved": [], "receipts": []}
    return {
        "revision": _revision(items, files),
        "changes": [_public(i, files) for i in items],
        "unsaved": _unsaved(items, files),
        "receipts": receipts(session_id),
    }


def statuses(session_id: str) -> dict:
    return {i.id: i.status for i in evaluate(session_id)[0]}


def refusals(session_id: str, ids) -> list:
    """Ids the user has moved on from. Whether the code still fits is the apply engine's job."""
    wanted = [str(i) for i in (ids or [])]
    if not wanted:
        return []
    items, _files = evaluate(session_id)
    by_id = {i.id: i for i in items}
    return [{"id": cid, "file": by_id[cid].path, "reason": _reason(by_id[cid])}
            for cid in wanted
            if cid in by_id and by_id[cid].status in SET_ASIDE + ("replaced",)]


# -- Composing ---------------------------------------------------------------

def _apply_edits(session_id: str, name: str, before: str, chosen: list) -> str:
    from models.schemas import SurgicalChange
    from services.surgical_editor import apply_changes_to_file

    outcome = apply_changes_to_file(
        name, [SurgicalChange(**i.change) for i in chosen],
        file_content=before, session_id=session_id, source="change_set")
    if outcome.failed_count or not isinstance(outcome.modified_content, str):
        raise ValueError(f"{outcome.failed_count} change(s) no longer match the file.")
    return outcome.modified_content


def _compose(session_id: str, ids, items: list, files: _Files, *, check: bool = True) -> tuple:
    wanted = set(ids or [])
    chosen = [i for i in items if i.id in wanted]
    groups: dict = {}
    for item in chosen:
        row = files.row(item) if item.kind == "edit" else files.by_name.get(item.path)
        groups.setdefault((row or {}).get("id") or item.path, (row, []))[1].append(item)

    out, failures = [], []
    for row, group in groups.values():
        name = group[0].path
        new_items = [i for i in group if i.kind == "new"]
        edits = [i for i in group if i.kind == "edit"]
        before = (row or {}).get("content")
        try:
            if new_items:
                after = new_items[-1].content
                if edits:
                    after = _apply_edits(session_id, name, after, edits)
            else:
                if row is None:
                    failures.append(f"{name}: the file is no longer part of this chat.")
                    continue
                after = _apply_edits(session_id, name, before or "", edits)
            # Every selected change must have landed and nothing applied may be lost.
            for item in edits:
                if presence(after, item.change) == "absent" and any(_code(item.change)):
                    raise ValueError("the selected changes do not combine cleanly.")
            for item in items:
                if (item.kind != "edit" or item.id in wanted or item.where not in ("applied", "saved", "in_file")
                        or (files.row(item) or {}).get("id") != (row or {}).get("id") or row is None):
                    continue
                if (presence(before or "", item.change) == "present" and presence(after, item.change) == "absent"
                        and not any(_collides(item, new, before or "") for new in edits)):
                    raise ValueError("applying this would undo a change you already applied.")
            if check:
                from services.write_gate import check_write
                held = check_write(name, before, after)
                if held:
                    raise ValueError(str(held)[:300])
        except (ValueError, TypeError) as exc:
            failures.append(f"{name}: {exc}")
            continue
        out.append({"file_id": (row or {}).get("id") or "", "filename": name,
                    "path": (row or {}).get("repo_path") or "", "before": before, "after": after,
                    "new": row is None, "language": group[0].language,
                    "change_ids": [i.id for i in group]})
    return out, failures


def compose(session_id: str, ids, *, check: bool = True) -> tuple:
    """``(files, failures)``: the chosen changes on top of the chat copies. Nothing is written."""
    items, files = evaluate(session_id)
    if not items:
        return [], []
    return _compose(session_id, ids, items, files, check=check)


# -- Writing -----------------------------------------------------------------

def record_receipt(session_id: str, by: str, entries: list) -> str:
    """Remember what a write did so it can be undone. ``entries`` hold before and after text."""
    if not session_id or not entries:
        return ""
    from database import get_db_ctx
    receipt_id = uuid.uuid4().hex[:12]
    with get_db_ctx() as conn:
        ensure(conn)
        conn.execute("INSERT INTO change_receipts (id, session_id, made_by, files) VALUES (?, ?, ?, ?)",
                     (receipt_id, session_id, by, json.dumps(entries)))
        conn.commit()
    return receipt_id


def receipts(session_id: str, limit: int = 5) -> list:
    from database import get_db_ctx
    with get_db_ctx() as conn:
        ensure(conn)
        rows = conn.execute(
            "SELECT id, created_at, made_by, files FROM change_receipts WHERE session_id = ? AND undone = 0 "
            "ORDER BY created_at DESC LIMIT ?", (session_id, limit)).fetchall()
    out = []
    for row in rows:
        try:
            entries = json.loads(row["files"])
        except (ValueError, TypeError):
            continue
        out.append({"id": row["id"], "at": str(row["created_at"]), "by": row["made_by"],
                    "files": [e.get("file") for e in entries]})
    return out


def _detail(exc: Exception) -> str:
    return str(getattr(exc, "detail", "") or exc)[:300]


def apply(session_id: str, ids, *, save_to_folder: bool = False, revision: str = "",
          by: str = "user", user_id: str = "") -> dict:
    """Apply exactly ``ids``. Everything is composed and checked before anything is written."""
    from routers.session_files import _update_session_file_impl, _upload_session_file_impl
    from routers.surgical import _mark_recorded

    items, files = evaluate(session_id)
    if revision and revision != _revision(items, files):
        raise ChangeSetError("The list changed since you looked at it. Review it again.")
    by_id = {i.id: i for i in items}
    unknown = [i for i in ids or [] if i not in by_id]
    if unknown:
        raise ChangeSetError("Some of those changes are not in this chat.", [{"id": i} for i in unknown])
    refused = [{"id": i, "file": by_id[i].path, "reason": _reason(by_id[i])}
               for i in ids if by_id[i].status not in APPLICABLE + DONE]
    if refused:
        raise ChangeSetError("Not applied. " + "; ".join(f"{r['file']}: {r['reason']}" for r in refused), refused)
    todo = [i for i in ids if by_id[i].status in APPLICABLE]
    planned, failures = _compose(session_id, todo, items, files)
    if failures:
        raise ChangeSetError("Nothing was applied. " + " ".join(failures), [{"reason": f} for f in failures])

    results, entries, written_ids = [], [], []
    for plan in planned:
        name = plan["filename"]
        try:
            if plan["new"]:
                made = _upload_session_file_impl(session_id, {
                    "filename": name, "content": plan["after"], "language": plan["language"], "origin": "created"})
                file_id = made["id"]
            else:
                file_id = plan["file_id"]
                _update_session_file_impl(
                    session_id, file_id, plan["after"], f"Applied {len(plan['change_ids'])} change(s)",
                    expected_sha=_sha(plan["before"] or ""))
        except Exception as exc:
            results.append({"file": name, "ok": False, "error": _detail(exc)})
            break
        written_ids.extend(plan["change_ids"])
        entries.append({"file_id": file_id, "file": name, "created": plan["new"],
                        "before": plan["before"], "after": plan["after"], "change_ids": plan["change_ids"]})
        results.append({"file": name, "file_id": file_id, "ok": True})
    stopped = len(results) < len(planned) or any(not r["ok"] for r in results)
    for plan in planned[len(results):]:
        results.append({"file": plan["filename"], "ok": False, "error": "Not written because an earlier file failed."})
    _mark_recorded(session_id, written_ids)
    receipt_id = record_receipt(session_id, by, entries)

    saved = None
    if save_to_folder and not stopped:
        already = [by_id[i] for i in ids if by_id[i].status in ("applied", "edited")]
        file_ids = [e["file_id"] for e in entries] + [(files.row(i) or {}).get("id") for i in already]
        saved = save(session_id, [f for f in dict.fromkeys(file_ids) if f], user_id=user_id)
    _dlog("change_set_apply", session_id=session_id, by=by, requested=len(ids or []), written=len(written_ids),
          files=len(entries), stopped=stopped, save=save_to_folder, receipt=receipt_id)
    return {"ok": not stopped, "receipt_id": receipt_id, "files": results, "saved": saved}


def save(session_id: str, file_ids: list, *, only_ids: list | None = None, user_id: str = "", by: str = "user") -> dict:
    """Write chat copies to the folder. ``only_ids`` keeps other applied edits out of those files."""
    from services.repo_apply import apply_files

    if not file_ids:
        return {"applied": [], "conflicts": [], "skipped": []}
    if only_ids is not None:
        _keep_only(session_id, file_ids, set(only_ids), by)
    result = apply_files(session_id, user_id, list(file_ids))
    _dlog("change_set_save", session_id=session_id, by=by, asked=len(file_ids),
          saved=len(result.get("applied") or []), conflicts=len(result.get("conflicts") or []))
    return result


def _keep_only(session_id: str, file_ids: list, keep: set, by: str) -> None:
    """Rebuild each chat copy as the folder text plus the chosen applied changes."""
    from routers.session_files import _update_session_file_impl

    items, files = evaluate(session_id)
    plans = []
    for file_id in file_ids:
        row = files.by_id.get(file_id)
        disk = files.disk(row)
        if row is None or disk is None:
            raise ChangeSetError("That file has no folder copy to build from.")
        here = [i for i in items if i.where in ("applied", "edited") and (files.row(i) or {}).get("id") == file_id]
        chosen = [i for i in here if i.id in keep]
        if not chosen:
            raise ChangeSetError(f"{row['filename']}: none of the selected changes are applied there.")
        try:
            after = _apply_edits(session_id, row["filename"], disk, chosen)
        except (ValueError, TypeError) as exc:
            raise ChangeSetError(f"{row['filename']}: {exc} Nothing was saved.") from exc
        plans.append((row, after, [i.id for i in here if i.id not in keep]))

    from database import get_db_ctx
    entries = []
    for row, after, dropped in plans:
        before = row.get("content") or ""
        _update_session_file_impl(session_id, row["id"], after, "Kept only selected changes",
                                  expected_sha=_sha(before))
        with get_db_ctx() as conn:
            for cid in dropped:
                conn.execute("DELETE FROM applied_changes WHERE session_id = ? AND change_id = ?", (session_id, cid))
            conn.commit()
        entries.append({"file_id": row["id"], "file": row["filename"], "created": False,
                        "before": before, "after": after, "change_ids": [], "restore_ids": dropped})
    record_receipt(session_id, by, entries)


def save_review(session_id: str) -> list:
    """For each unsaved file: what saving would change in the folder."""
    items, files = evaluate(session_id)
    if files is None:
        return []
    out = []
    for entry in _unsaved(items, files):
        row = files.by_id[entry["file_id"]]
        disk = files.disk(row)
        chat = row.get("content") or ""
        diff = "\n".join(difflib.unified_diff(
            _lines(disk or ""), _lines(chat), "folder", "after save", lineterm="", n=3))
        try:
            expected = _apply_edits(session_id, row["filename"], disk or "",
                                    [i for i in items if i.id in entry["change_ids"] and i.kind == "edit"])
        except (ValueError, TypeError):
            expected = None
        out.append({**entry, "diff": diff,
                    "other_edits": disk is not None and (expected is None or _lines(expected) != _lines(chat))})
    return out


def undo(session_id: str, receipt_id: str, *, by: str = "user") -> dict:
    """Put back the files one write changed, unless they have changed since."""
    from database import get_db_ctx
    from routers.session_files import _update_session_file_impl
    from routers.surgical import _mark_recorded
    from services.repo_apply import sync_undo_to_disk

    with get_db_ctx() as conn:
        ensure(conn)
        row = conn.execute("SELECT files FROM change_receipts WHERE id = ? AND session_id = ? AND undone = 0",
                           (receipt_id, session_id)).fetchone()
    if not row:
        raise ChangeSetError("There is nothing to undo for that receipt.")
    results = []
    for entry in reversed(json.loads(row["files"])):
        name, file_id = entry["file"], entry["file_id"]
        with get_db_ctx() as conn:
            current = conn.execute("SELECT content FROM session_files WHERE id = ? AND session_id = ?",
                                   (file_id, session_id)).fetchone()
        if not current or current["content"] != entry["after"]:
            results.append({"file": name, "ok": False, "error": "Changed since then, so it was left alone."})
            continue
        disk = ""
        try:
            if entry.get("created"):
                with get_db_ctx() as conn:
                    conn.execute("DELETE FROM session_files WHERE id = ? AND session_id = ?", (file_id, session_id))
                    conn.commit()
                disk = "kept"
            else:
                _update_session_file_impl(session_id, file_id, entry["before"] or "", "Undo",
                                          expected_sha=_sha(entry["after"]))
                disk = sync_undo_to_disk(session_id, file_id, entry["after"], _sha(entry["before"] or ""))
        except Exception as exc:
            results.append({"file": name, "ok": False, "error": _detail(exc)})
            continue
        with get_db_ctx() as conn:
            for cid in entry.get("change_ids") or []:
                conn.execute("DELETE FROM applied_changes WHERE session_id = ? AND change_id = ?", (session_id, cid))
            conn.commit()
        _mark_recorded(session_id, entry.get("restore_ids") or [])
        results.append({"file": name, "ok": True, "disk": disk})
    if any(r["ok"] for r in results):
        with get_db_ctx() as conn:
            conn.execute("UPDATE change_receipts SET undone = 1 WHERE id = ? AND session_id = ?",
                         (receipt_id, session_id))
            conn.commit()
    _dlog("change_set_undo", session_id=session_id, by=by, receipt=receipt_id,
          ok=sum(1 for r in results if r["ok"]), failed=sum(1 for r in results if not r["ok"]))
    return {"ok": all(r["ok"] for r in results), "files": results}


def set_aside(session_id: str, ids, *, by: str = "user", reason: str = "") -> int:
    from database import get_db_ctx
    from services import change_resolutions as cr
    count = 0
    for cid in ids or []:
        with get_db_ctx() as conn:
            ensure(conn)
            conn.execute("DELETE FROM proposal_overrides WHERE session_id = ? AND change_id = ?", (session_id, cid))
            conn.commit()
        if cr.set_state(session_id, cid, "dismissed", by=by, reason=reason):
            count += 1
    return count


def include(session_id: str, ids) -> int:
    """Make these the newest wish: restore a removed change, or bring back an older option."""
    from database import get_db_ctx
    from services import change_resolutions as cr
    count = 0
    for cid in ids or []:
        cr.clear(session_id, cid)
        with get_db_ctx() as conn:
            ensure(conn)
            conn.execute("DELETE FROM proposal_overrides WHERE session_id = ? AND change_id = ?", (session_id, cid))
            conn.execute("INSERT INTO proposal_overrides (session_id, change_id) VALUES (?, ?)", (session_id, cid))
            conn.commit()
        count += 1
    return count
