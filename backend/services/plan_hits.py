"""Plan hits: the plans a plans_request found, read back out of its result text.

Pure module, no database import, so plan_search.py (which writes the text) and
tool_activity.py (which reports hits to the app) share one format. A test round
trips plan_search.execute_plans_request through plan_hits_from_text.
"""
from __future__ import annotations

import re

UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_LIST_LINE = re.compile(rf"^- \[(?P<title>.+)\]\(#plan/(?P<id>{_UUID})\)(?P<meta>.*)$")
_READ_LINE = re.compile(rf"^\[(?P<title>.+)\]\(#plan/(?P<id>{_UUID})\)\s*$")
MAX_HITS = 5
MAX_TEXT = 160


def one_line(text: str, default: str = "") -> str:
    """Collapse whitespace so a value cannot break the line a parser reads."""
    return re.sub(r"\s+", " ", text or "").strip() or default


def link_title(title: str) -> str:
    """One line with no square brackets, so the markdown link stays valid."""
    return one_line(title, "Plan").replace("[", "(").replace("]", ")")


def plan_hits_from_text(text: str, limit: int = MAX_HITS) -> list[dict]:
    """[{id, title, meta}] from a search, list or read result. Never raises."""
    lines = (text or "").splitlines()
    first = next((ln for ln in lines if ln.strip()), "")
    if first.startswith("- ["):
        pattern, scan = _LIST_LINE, lines
    elif first.startswith("["):
        # A read result is the link, a blank line, then the plan body. The body
        # can hold other #plan/ links, so only the first line counts.
        pattern, scan = _READ_LINE, [first]
    else:
        return []
    hits: list[dict] = []
    seen: set[str] = set()
    for line in scan:
        m = pattern.match(line)
        if not m or m["id"] in seen:
            continue
        seen.add(m["id"])
        meta = (m.groupdict().get("meta") or "").strip(" ·")
        hits.append({
            "id": m["id"],
            "title": m["title"][:MAX_TEXT],
            "meta": meta[:MAX_TEXT],
        })
        if len(hits) >= limit:
            break
    return hits


def clean_hits(raw, limit: int = MAX_HITS) -> list[dict]:
    """Hits safe to store and send: uuid ids only, short one-line text, no dupes."""
    out: list[dict] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        pid = item.get("id")
        if not isinstance(pid, str) or not UUID_RE.match(pid) or pid in seen:
            continue
        seen.add(pid)
        out.append({
            "id": pid,
            "title": one_line(str(item.get("title") or ""), "Plan")[:MAX_TEXT],
            "meta": one_line(str(item.get("meta") or ""))[:MAX_TEXT],
        })
        if len(out) >= limit:
            break
    return out


def plans_lookup_done(rows) -> bool:
    """True when a plans row finished and found at least one plan."""
    return any(
        isinstance(r, dict) and r.get("kind") == "plans"
        and r.get("status") == "done" and r.get("plans")
        for r in (rows or [])
    )
