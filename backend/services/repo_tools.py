"""Read tools for a chat that has a local repository open.

The model asks with <repo_request>{"tool":"read_repo_file","path":"..."}</repo_request>
on Claude, GPT, and Gemini, and with the request_repo function on Grok.
A read is copied into session_files so a later edit stays staged until Apply.
Offline mode does not get these tools.
"""
import fnmatch
import json
import os
import re
import subprocess
from pathlib import Path

from fastapi import HTTPException

from database import _dlog
from services.limits import (
    SEARCH_HITS_PER_FILE, SEARCH_MAX_HITS,
    REPO_SEARCH_MAX_TERMS, REPO_SEARCH_HITS_PER_FILE, REPO_SEARCH_MAX_HITS,
    REPO_SEARCH_MAX_CHARS, REPO_LIST_MAX, REPO_FIND_MAX, REPO_READ_MAX_CHARS,
    REPO_ALL_FILES_LIMIT,
)
from services.ripgrep import ripgrep_path
from services.repositories import (
    detect_git,
    git_diff_text,
    git_status_text,
    repository_for_session,
    resolve_inside,
    _git,
)
from services.repo_apply import stage_path

_TOOLS = ("list_repo_files", "find_files", "read_repo_file", "search_repo",
          "find_symbol", "outline", "semantic_search", "read_lints",
          "git_status", "git_diff")
_DIFF_FIELDS = ("scope", "base", "head", "view", "dots")
_DIFF_FIELD_MAX = 200
_MAX_LIST = REPO_LIST_MAX
_FIND_MAX = REPO_FIND_MAX
_ALL_FILES_LIMIT = REPO_ALL_FILES_LIMIT
_MAX_HITS = SEARCH_MAX_HITS
_MAX_RETURN = REPO_READ_MAX_CHARS


def session_repo(session_id: str):
    from database import USE_POSTGRES
    if USE_POSTGRES:
        return None
    repo = repository_for_session(session_id)
    if not repo or repo.get("missing") or repo.get("removed_at"):
        return None
    return repo


def prompt_section(repo: dict) -> str:
    from services.agent_tool_spec import repo_text
    return repo_text("tag", repo)


def parse_repo_request(raw: str):
    try:
        data = json.loads(raw or "")
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    tool = str(data.get("tool") or "").strip()
    if tool not in _TOOLS:
        return {"_error": f"Unknown repo tool '{tool}'. Use one of: {', '.join(_TOOLS)}."}
    terms = data.get("terms") or []
    if isinstance(terms, str):
        terms = [terms]
    if not isinstance(terms, list):
        terms = []
    parsed = {
        "tool": tool,
        "path": str(data.get("path") or "").strip(),
        "terms": [str(t) for t in terms if str(t).strip()][:REPO_SEARCH_MAX_TERMS],
        "pattern": str(data.get("pattern") or "").strip()[:200],
    }
    try:
        start_line = int(data.get("start_line") or 0)
    except (TypeError, ValueError):
        start_line = 0
    if start_line > 0:
        parsed["start_line"] = start_line
    # search_repo / paging fields. Added only when sent, so the other tools
    # keep their exact parsed shape.
    regex = str(data.get("regex") or "").strip()[:400]
    if regex:
        parsed["regex"] = regex
    globs = data.get("glob") or []
    if isinstance(globs, str):
        globs = [globs]
    if isinstance(globs, list):
        globs = [str(g).strip()[:200] for g in globs if str(g).strip()][:10]
        if globs:
            parsed["glob"] = globs
    query = str(data.get("query") or "").strip()[:500]
    if query:
        parsed["query"] = query
    for field, ceiling in (("context", 10), ("max_hits", REPO_SEARCH_MAX_HITS),
                           ("offset", 10_000_000), ("limit", 30)):
        try:
            value = int(data.get(field) or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            parsed[field] = min(value, ceiling)
    if data.get("case") in ("smart", "insensitive", "sensitive"):
        parsed["case"] = data["case"]
    if data.get("files_only") is True:
        parsed["files_only"] = True
    # Only git_diff reads these, and only when the model actually sent them,
    # so the parsed shape of the other tools stays exactly as it was.
    if tool == "git_diff":
        for field in _DIFF_FIELDS:
            raw = data.get(field)
            if isinstance(raw, str) and raw.strip():
                parsed[field] = raw.strip()[:_DIFF_FIELD_MAX]
    # read_lints only. Keep every other tool's parsed shape identical.
    if tool == "read_lints":
        raw_paths = data.get("paths")
        paths: list = []
        if isinstance(raw_paths, str) and raw_paths.strip():
            paths = [raw_paths.strip()[:200]]
        elif isinstance(raw_paths, list):
            for item in raw_paths:
                if isinstance(item, str) and item.strip():
                    paths.append(item.strip()[:200])
                if len(paths) >= 10:
                    break
        if paths:
            parsed["paths"] = paths
    return parsed


def _ignored_walk(root: str, prefix: str, limit: int = _MAX_LIST):
    from routers.files import IGNORED_DIRS, IGNORED_EXTS
    base = resolve_inside(root, prefix) if prefix else Path(os.path.realpath(root))
    found = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS and not d.startswith("."))
        for name in sorted(filenames):
            if Path(name).suffix.lower() in IGNORED_EXTS:
                continue
            full = Path(dirpath) / name
            rel = str(full.relative_to(os.path.realpath(root))).replace(os.sep, "/")
            found.append(rel)
            if len(found) >= limit:
                return found
    return found


def _all_files(root: str, prefix: str, limit: int = _ALL_FILES_LIMIT):
    """(paths, total). A caller must not claim a clean miss on a list it only partly saw."""
    code, out, _err = _git(
        root,
        ["ls-files", "--cached", "--others", "--exclude-standard", "--", prefix or "."],
        timeout=30,
    )
    if code == 0 and out:
        lines = [ln for ln in out.splitlines() if ln.strip()]
        if prefix:
            p = prefix.rstrip("/")
            lines = [ln for ln in lines if ln.startswith(p + "/") or ln == p]
        return lines[:limit], len(lines)
    found = _ignored_walk(root, prefix, limit=limit)
    return found, len(found)


def _find_files(root: str, pattern: str, prefix: str = "", offset: int = 0) -> str:
    if not pattern:
        return "find_files needs a pattern, for example PlanCard or **/*.tsx."
    if prefix:
        resolve_inside(root, prefix)
    needle = pattern.lower()
    is_glob = any(c in needle for c in "*?[")

    def hit(rel: str) -> bool:
        low = rel.lower()
        base = low.rsplit("/", 1)[-1]
        if is_glob:
            return fnmatch.fnmatch(low, needle) or fnmatch.fnmatch(base, needle)
        return needle in low

    files, total = _all_files(root, prefix)
    found = [f for f in files if hit(f)]
    found.sort(key=lambda f: (needle not in f.rsplit("/", 1)[-1].lower(), len(f)))
    if not found:
        if total > len(files):
            return (
                f"No match for '{pattern}' in the first {len(files)} of {total} files. "
                "Narrow with path, or use search_repo."
            )
        return (
            f"No files match '{pattern}'. Try a shorter pattern, "
            "or list_repo_files with a path."
        )
    page = found[offset:offset + _FIND_MAX]
    text = "\n".join(page)
    rest = len(found) - offset - len(page)
    if rest > 0:
        text += (
            f'\n... {rest} more. Narrow the pattern, set path, '
            f'or add "offset": {offset + len(page)}.'
        )
    return text


def _list_files(root: str, prefix: str, offset: int = 0) -> str:
    code, out, _err = _git(root, ["ls-files", "--", prefix or "."], timeout=30)
    if code == 0 and out:
        lines = [ln for ln in out.splitlines() if ln.strip()]
    else:
        lines = _ignored_walk(root, prefix, limit=_ALL_FILES_LIMIT)
    if prefix:
        lines = [ln for ln in lines if ln.startswith(prefix.rstrip("/") + "/") or ln == prefix]
    shown = lines[offset:offset + _MAX_LIST]
    if not shown:
        return "No files found."
    text = "\n".join(shown)
    rest = len(lines) - offset - len(shown)
    if rest > 0:
        text += f'\n... {rest} more. Add "offset": {offset + len(shown)}.'
    return text


_MAX_TEXT_BYTES = 1_000_000
_BINARY_PROBE = 8192
_SEARCH_BYTE_BUDGET = 20 * 1024 * 1024
_SEARCH_SECONDS = 10
# One log must not fill the match list. Cursor's search skips generated
# data the same way and keeps going with the source matches it has.
_SEARCH_SKIP_SUFFIXES = {".jsonl", ".log", ".ndjson"}
_HITS_PER_FILE = SEARCH_HITS_PER_FILE
_SEARCH_CONTINUE = (
    "\nThese are the first matches, not every file. "
    "Read the file you need and write the edit."
)


def _unreadable_reason(path: Path) -> str:
    """Skip a file that is too large or binary. Empty string means it is text."""
    try:
        size = path.stat().st_size
    except OSError:
        return "unreadable"
    if size > _MAX_TEXT_BYTES:
        return "too_large"
    try:
        with path.open("rb") as handle:
            probe = handle.read(_BINARY_PROBE)
    except OSError:
        return "unreadable"
    if b"\x00" in probe:
        return "binary"
    return ""


def _search_skip(rel: str) -> bool:
    return Path(rel).suffix.lower() in _SEARCH_SKIP_SUFFIXES


def _take_hit(hits: list, per_file: dict, rel: str, line: str) -> bool:
    """Keep a match unless this file already has its share. True when full."""
    if per_file.get(rel, 0) >= _HITS_PER_FILE:
        return len(hits) >= _MAX_HITS
    per_file[rel] = per_file.get(rel, 0) + 1
    hits.append(line[:240])
    return len(hits) >= _MAX_HITS


_RG_TIMEOUT_S = 20
_RG_STDOUT_MAX = 8 * 1024 * 1024
_SEARCH_EXCLUDE_GLOBS = tuple(f"!*{s}" for s in sorted(_SEARCH_SKIP_SUFFIXES))
_RG_LINE = re.compile(r"(\d+)([:-])")


def build_rg_argv(rg, *, terms=(), regex="", globs=(), context=0,
                  case="smart", files_only=False, scope=""):
    """argv for one ripgrep run. Pure, so tests can assert on it.

    --null puts a NUL after every printed path, so a path such as a-1-b.py
    cannot be confused with the line number that follows it.
    """
    argv = [rg, "--null", "--line-number", "--no-heading", "--with-filename",
            "--color", "never", "--max-columns", "400",
            "--max-columns-preview", "--no-messages"]
    argv.append({"insensitive": "--ignore-case",
                 "sensitive": "--case-sensitive"}.get(case, "--smart-case"))
    if context > 0:
        argv += ["--context", str(min(context, 10))]
    if files_only:
        argv.append("--files-with-matches")
    if regex:
        argv += ["--regexp", regex]
    else:
        argv.append("--fixed-strings")
        for term in terms:
            argv += ["--regexp", term]
    for g in [g for g in globs if g] or _SEARCH_EXCLUDE_GLOBS:
        argv += ["--glob", g]
    return argv + (["--", scope] if scope else [])


def _run_rg(root, argv):
    """(stdout, timed_out, capped). stdout is None when rg could not run or failed."""
    try:
        proc = subprocess.run(argv, cwd=root, capture_output=True, text=True,
                              errors="replace", timeout=_RG_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return "", True, False
    except OSError:
        return None, False, False
    if proc.returncode not in (0, 1):
        return None, False, False
    out = proc.stdout
    return out[:_RG_STDOUT_MAX], False, len(out) > _RG_STDOUT_MAX


def _page_hits(lines, *, offset, max_hits, per_file, max_chars):
    """(kept_lines, matches_shown, total_matches, files, more).

    Only match lines count as hits. Context lines ride with the match they
    belong to, and are dropped with it.
    """
    kept, counts, pending = [], {}, []
    size = seen = shown = 0
    keeping = more = False
    for raw in lines:
        rel, nul, rest = raw.partition("\0")
        head = _RG_LINE.match(rest) if nul else None
        if not head:
            pending, keeping = [], False
            continue
        line = f"{rel}:{rest}"[:400]
        if head.group(2) == "-":
            (kept if keeping else pending).append(line)
            continue
        keeping = False
        if counts.get(rel, 0) >= per_file:
            pending = []
            continue
        counts[rel] = counts.get(rel, 0) + 1
        seen += 1
        block = pending + [line]
        pending = []
        if seen <= offset:
            continue
        cost = sum(len(b) + 1 for b in block)
        if shown >= max_hits or size + cost > max_chars:
            more = True
            continue
        kept += block
        size += cost
        shown += 1
        keeping = True
    return kept, shown, seen, len(counts), more


def _search(root, terms, prefix="", *, regex="", globs=(), context=0,
            case="smart", files_only=False, max_hits=REPO_SEARCH_MAX_HITS, offset=0):
    if not terms and not regex:
        return "search_repo needs terms or regex."
    prefix = (prefix or "").strip().strip("/")
    rg = ripgrep_path()
    if not rg:
        if not terms:
            return "Regex search needs ripgrep, which this machine does not have. Use terms."
        return _search_fallback(root, terms, prefix)
    if prefix:
        resolve_inside(root, prefix)
    argv = build_rg_argv(rg, terms=terms, regex=regex, globs=globs, context=context,
                         case=case, files_only=files_only, scope=prefix)
    out, timed_out, capped = _run_rg(root, argv)
    if out is None:
        if regex:
            return "ripgrep rejected that search. Check the regex syntax."
        return _search_fallback(root, terms, prefix)
    if files_only:
        paths = [p for p in out.split("\0") if p.strip()]
        page = paths[offset:offset + max_hits]
        if not page:
            return "No matches."
        text = "\n".join(p.strip() for p in page)
        if offset + len(page) < len(paths):
            text += (f"\nShowing {offset + 1}-{offset + len(page)} of {len(paths)} files. "
                     f'Next page: add "offset": {offset + len(page)}.')
        return text
    kept, shown, total, files, more = _page_hits(
        out.splitlines(), offset=offset, max_hits=max_hits,
        per_file=REPO_SEARCH_HITS_PER_FILE, max_chars=REPO_SEARCH_MAX_CHARS)
    if not kept:
        if timed_out:
            return "Search timed out. Narrow it with path or glob."
        return "No matches."
    text = "\n".join(kept)
    approx = "at least " if (capped or timed_out) else ""
    text += (f"\nShowing matches {offset + 1}-{offset + shown} of {approx}{total} "
             f"in {files} files.")
    if more or capped:
        text += f' Next page: add "offset": {offset + shown}.'
    if timed_out:
        text += " Search stopped after 20 seconds; narrow it with path or glob."
    return text


def _search_fallback(root: str, terms: list, prefix: str = "") -> str:
    if not terms:
        return "search_repo needs a terms array."
    hits = []
    per_file = {}
    more = False
    prefix = (prefix or "").strip().strip("/")
    git = detect_git(root)
    if git["is_git"]:
        exclude = [f":(exclude)*{suffix}" for suffix in sorted(_SEARCH_SKIP_SUFFIXES)]
        scope = prefix or "."
        for term in terms:
            code, out, _err = _git(
                root,
                [
                    "grep", "-n", "-I", "-i", "-F", "--untracked",
                    "-e", term, "--", scope, *exclude,
                ],
                timeout=12,
            )
            if code not in (0, 1):
                continue
            for line in out.splitlines():
                rel = line.split(":", 1)[0]
                if _search_skip(rel):
                    continue
                if _take_hit(hits, per_file, rel, line):
                    more = True
                    break
            if more:
                break
    else:
        import time as _time
        started = _time.monotonic()
        scanned = 0
        lowered = [t.lower() for t in terms]
        root_real = os.path.realpath(root)
        walk_root = root_real
        if prefix:
            candidate = os.path.realpath(os.path.join(root_real, prefix))
            if candidate.startswith(root_real + os.sep) and os.path.isdir(candidate):
                walk_root = candidate
        for dirpath, dirnames, filenames in os.walk(walk_root):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in {".git", "node_modules", "__pycache__", "dist", "build", ".next", "venv", ".venv"}
                and not d.startswith(".")
            )
            for name in sorted(filenames):
                if _time.monotonic() - started > _SEARCH_SECONDS or scanned >= _SEARCH_BYTE_BUDGET:
                    more = True
                    break
                if _search_skip(name):
                    continue
                full = Path(dirpath) / name
                rel = os.path.relpath(str(full), root_real).replace(os.sep, "/")
                if prefix and rel != prefix and not rel.startswith(prefix + "/"):
                    continue
                try:
                    path = resolve_inside(root, rel)
                except HTTPException:
                    continue
                if _unreadable_reason(path):
                    continue
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                scanned += size
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for i, line in enumerate(text.splitlines(), start=1):
                    if per_file.get(rel, 0) >= _HITS_PER_FILE:
                        break
                    if any(term in line.lower() for term in lowered):
                        if _take_hit(hits, per_file, rel, f"{rel}:{i}:{line[:200]}"):
                            more = True
                            break
                if more:
                    break
            if more:
                break
    if not hits and not more:
        return "No matches."
    text = "\n".join(hits) if hits else "No matches."
    if more:
        text += _SEARCH_CONTINUE
    return text


def _read_window(content: str, start_line: int):
    """A slice of a long file. The caller is told the next line to request."""
    lines = content.splitlines()
    total = len(lines)
    start = start_line if start_line and start_line > 0 else 1
    if total and start > total:
        start = total
    chosen = []
    size = 0
    end = start - 1
    for number, line in enumerate(lines[start - 1:], start=start):
        piece = line + "\n"
        if chosen and size + len(piece) > _MAX_RETURN:
            break
        chosen.append(line)
        size += len(piece)
        end = number
    continues = bool(total) and end < total
    return start, end, total, "\n".join(chosen), continues


def _read_disk_window(path, start_line, max_chars=REPO_READ_MAX_CHARS):
    """A line window from a file too large to load into the chat.

    Does not count total lines: on a 200 MB file that is a full read for a
    number nobody uses. The caller gets the next line to ask for instead.
    """
    start = max(1, int(start_line or 1))
    chosen, size, end = [], 0, start - 1
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, start=1):
            if number < start:
                continue
            if chosen and size + len(line) > max_chars:
                return start, end, "".join(chosen), True
            chosen.append(line)
            size += len(line)
            end = number
    return start, end, "".join(chosen), False


def _read_huge(target, rel, start_line):
    """read_repo_file for a file over the staging limit: shown, never loaded into the chat."""
    try:
        with target.open("rb") as handle:
            if b"\x00" in handle.read(_BINARY_PROBE):
                return "That file looks binary, so it was not opened."
    except OSError:
        return "That file could not be read."
    start, end, body, continues = _read_disk_window(target, start_line)
    if not body:
        return f"start_line {start} is past the end of {rel}."
    more = ""
    if continues:
        more = f"\nFile continues at line {end + 1}. Call read_repo_file with start_line {end + 1}."
    return (
        f"FILE: {rel} lines {start}-{end}\n"
        "This file is over 1 MB, so it is shown here but not loaded into the chat, "
        "and edits to it cannot be staged from this chat. Use outline to find a "
        f"symbol's line.{more}\n```\n{body}\n```"
    )


def load_requested_file(session_id: str, user_id: str, name: str,
                        session_files=None, content_lookup=None) -> str:
    """Load a file the agent asked for by name from the open folder.

    Used by request_file, which is meant for files already in the chat: when
    the file is on disk instead, load it rather than asking the user. Tries the
    exact path, then a single filename match. Returns the loaded filename, or
    "" when there is no open folder, no unique match, or the file cannot be staged.
    """
    name = (name or "").strip().removeprefix("./")
    # A ~/ or absolute name means exactly that file, never a project namesake.
    if not name or name.startswith(("~", "/")) or not session_repo(session_id):
        return ""

    def _read(path: str) -> str:
        note = execute_repo_tool(
            session_id, user_id, {"tool": "read_repo_file", "path": path},
            session_files=session_files, content_lookup=content_lookup,
        )
        return path if note.startswith("FILE: ") else ""

    loaded = _read(name)
    if loaded:
        return loaded
    base = name.rsplit("/", 1)[-1]
    found = execute_repo_tool(
        session_id, user_id, {"tool": "find_files", "pattern": base},
        session_files=session_files, content_lookup=content_lookup,
    )
    if found.startswith(("No files match", "No match for")):
        return ""
    paths = [ln for ln in found.splitlines() if ln and not ln.startswith("...")]
    exact = [p for p in paths if p.rsplit("/", 1)[-1].lower() == base.lower()]
    if len(exact) == 1 and "\n..." not in found:
        return _read(exact[0])
    return ""


def execute_repo_tool(session_id: str, user_id: str, data: dict, session_files=None, content_lookup=None) -> str:
    """Run one repo tool. Always returns text. Never raises."""
    try:
        if not isinstance(data, dict):
            return "Repo request was not a JSON object."
        if data.get("_error"):
            return str(data["_error"])
        if data.get("_invalid"):
            return "The <repo_request> body was not valid JSON. Use {\"tool\":\"git_status\"}."
        repo = session_repo(session_id)
        if not repo:
            return "This chat has no open folder."
        if user_id and repo.get("user_id") and repo["user_id"] != user_id:
            return "This folder belongs to a different account."
        tool = data.get("tool") or ""
        root = repo["root_path"]
        if tool == "git_status":
            return git_status_text(root, session_id)
        if tool == "git_diff":
            return git_diff_text(
                root,
                scope=data.get("scope") or "",
                base=data.get("base") or "",
                head=data.get("head") or "",
                view=data.get("view") or "",
                path=data.get("path") or "",
                dots=data.get("dots") or "",
            )
        if tool == "list_repo_files":
            return _list_files(root, data.get("path") or "", offset=data.get("offset") or 0)
        if tool == "find_files":
            pat = data.get("pattern") or ""
            if not pat:
                terms = data.get("terms") or []
                pat = terms[0] if terms else ""
            return _find_files(root, pat, data.get("path") or "", offset=data.get("offset") or 0)
        if tool == "search_repo":
            return _search(
                root, data.get("terms") or [], data.get("path") or "",
                regex=data.get("regex") or "", globs=data.get("glob") or (),
                context=data.get("context") or 0, case=data.get("case") or "smart",
                files_only=bool(data.get("files_only")),
                max_hits=data.get("max_hits") or REPO_SEARCH_MAX_HITS,
                offset=data.get("offset") or 0,
            )
        if tool == "find_symbol":
            from services.repo_symbols import find_symbol
            return find_symbol(repo, data.get("pattern") or "", data.get("path") or "")
        if tool == "semantic_search":
            from services.semantic_index import search
            return search(repo, data.get("query") or "", data.get("path") or "",
                          limit=data.get("limit") or 10)
        if tool == "read_lints":
            from services.repo_lints import lint_paths
            paths = list(data.get("paths") or [])
            if not paths and data.get("path"):
                paths = [data["path"]]
            return lint_paths(
                repo, paths, content_lookup=content_lookup, session_id=session_id,
            )
        if tool == "outline":
            from services.repo_symbols import outline
            return outline(root, data.get("path") or "")
        if tool == "read_repo_file":
            path = data.get("path") or ""
            if not path:
                return "read_repo_file needs a path."
            try:
                target = resolve_inside(root, path)
            except HTTPException:
                return "That path is outside the open folder."
            why = _unreadable_reason(target) if target.is_file() else "missing"
            if why == "too_large":
                return _read_huge(target, path, data.get("start_line") or 1)
            if why == "binary":
                return "That file looks binary, so it was not opened."
            if why == "unreadable":
                return "That file could not be read."
            if why == "missing":
                base = path.rsplit("/", 1)[-1]
                near = _find_files(root, base)
                if near.startswith(("No files match", "No match for")):
                    hint = "\nUse find_files with part of the name."
                else:
                    hint = f"\nSimilar paths:\n{near}"
                return f"No such file: {path}.{hint}"
            staged = stage_path(session_id, user_id or repo.get("user_id") or "", repo["id"], path)
            content = staged.get("content") or ""
            filename = staged["filename"]
            entry = {
                "id": staged["id"],
                "filename": filename,
                "content": content,
                "repo_path": filename,
                "base_sha": staged.get("base_sha") or "",
                "language": "",
                "file_type": "code",
            }
            if isinstance(session_files, list):
                session_files[:] = [sf for sf in session_files if sf.get("filename") != filename]
                session_files.append(entry)
            if isinstance(content_lookup, dict):
                content_lookup[filename] = content
            note = "Loaded into this chat."
            if staged.get("kept_edits"):
                note = "This chat already has edits to this file, so the disk copy was not reloaded."
            start, end, total, body, continues = _read_window(content, int(data.get("start_line") or 1))
            span = f"lines {start}-{end} of {total}"
            more = ""
            if continues:
                more = (
                    f"\nFile continues at line {end + 1}. "
                    f"Call read_repo_file with start_line {end + 1}. "
                    "Then write the edit."
                )
            _dlog("repo_tool_read", session_id=session_id, filename=filename, start_line=start)
            return f"FILE: {filename} {span}\n{note}{more}\n```\n{body}\n```"
        return f"Unknown repo tool '{tool}'."
    except Exception as exc:
        detail = getattr(exc, "detail", None) or str(exc)
        return f"Repo tool failed: {detail}"
