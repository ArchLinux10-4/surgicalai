"""Symbol index for an open folder: where a name is defined, across thousands of files.

Content search stays with ripgrep, which is always fresh. This index covers
symbol names, which is what stops being navigable at scale. One small SQLite
database per repository lives under the app state directory.
"""
import os
import sqlite3
import threading
import time

import database
from services.ast_parser import ASTParser, detect_language

_SCHEMA = """
CREATE TABLE IF NOT EXISTS indexed_files(
  path TEXT PRIMARY KEY, mtime REAL NOT NULL, size INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS symbols(
  id INTEGER PRIMARY KEY, path TEXT NOT NULL, name TEXT NOT NULL,
  kind TEXT, line INTEGER, parent TEXT);
CREATE INDEX IF NOT EXISTS symbols_path ON symbols(path);
CREATE VIRTUAL TABLE IF NOT EXISTS symbols_fts USING fts5(
  name, content='symbols', content_rowid='id', tokenize="unicode61");
CREATE TRIGGER IF NOT EXISTS symbols_ai AFTER INSERT ON symbols BEGIN
  INSERT INTO symbols_fts(rowid, name) VALUES (new.id, new.name); END;
CREATE TRIGGER IF NOT EXISTS symbols_ad AFTER DELETE ON symbols BEGIN
  INSERT INTO symbols_fts(symbols_fts, rowid, name) VALUES('delete', old.id, old.name); END;
"""
_PARSE_MAX_BYTES = 2_000_000
_OUTLINE_MAX_BYTES = 20_000_000
_FRESH_SECONDS = 30
# Data and prose files have no definitions worth indexing.
_SKIP_LANGUAGES = {"plaintext", "json", "yaml", "markdown"}

_threads: dict = {}
_fresh_until: dict = {}
_incomplete: dict = {}  # repo id -> the last refresh stopped on a budget, not on the end
_lock = threading.Lock()


def _connect(repo_id):
    folder = database.DB_DIR / "symbol-index"
    folder.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(folder / f"{repo_id}.db"), timeout=10)
    conn.executescript(_SCHEMA)
    return conn


def index_files(repo_id):
    """Every on-disk file belonging to one repo's indexes (symbol and semantic)."""
    out = []
    for folder in ("symbol-index", "semantic-index"):
        base = database.DB_DIR / folder / repo_id
        for suffix in (".db", ".db-wal", ".db-shm"):
            out.append(base.with_name(base.name + suffix))
    return out


def remove_index(repo_id):
    """Delete a repo's index files. Stops a running semantic index first: its connect()
    would otherwise recreate the database right after it is deleted."""
    try:
        from services.semantic_index import cancel
        cancel(repo_id)
    except Exception:
        pass
    for path in index_files(repo_id):
        try:
            path.unlink()
        except OSError:
            pass


def _match_query(name):
    """A quoted prefix phrase. A raw name containing - or $ is an FTS5 syntax error."""
    return '"' + name.replace('"', '""') + '"*'


def refresh(repo, budget_files=1500, budget_s=3.0):
    """Index changed files until a budget runs out. Returns how many files were parsed."""
    from services.repo_tools import _all_files

    root = repo["root_path"]
    if not os.path.isdir(root):
        # A missing folder lists as zero files; treating that as "everything was
        # deleted" would erase the whole index (unmounted drive, renamed folder).
        return 0
    paths, total = _all_files(root, "")
    started, done = time.monotonic(), 0
    parser = ASTParser()
    conn = _connect(repo["id"])
    try:
        known = {p: (m, s) for p, m, s in conn.execute(
            "SELECT path, mtime, size FROM indexed_files")}
        if total <= len(paths):
            # Only forget a file when the list was complete; a truncated list
            # would otherwise delete everything past the cut.
            for gone in set(known) - set(paths):
                conn.execute("DELETE FROM symbols WHERE path = ?", (gone,))
                conn.execute("DELETE FROM indexed_files WHERE path = ?", (gone,))
        _incomplete[repo["id"]] = False
        for rel in paths:
            if done >= budget_files or time.monotonic() - started > budget_s:
                _incomplete[repo["id"]] = True
                break
            if detect_language(rel) in _SKIP_LANGUAGES:
                continue
            full = os.path.join(root, rel)
            try:
                st = os.stat(full)
            except OSError:
                continue
            if known.get(rel) == (st.st_mtime, st.st_size):
                continue
            done += 1
            conn.execute("DELETE FROM symbols WHERE path = ?", (rel,))
            if st.st_size <= _PARSE_MAX_BYTES:
                try:
                    with open(full, encoding="utf-8", errors="replace") as handle:
                        smap = parser.parse(handle.read(), rel)
                    conn.executemany(
                        "INSERT INTO symbols(path, name, kind, line, parent) VALUES (?,?,?,?,?)",
                        [(rel, s.name, s.symbol_type.value, s.start_line, s.parent)
                         for s in smap.symbols])
                except Exception:
                    pass  # a file that will not parse is recorded and not retried
            conn.execute("INSERT OR REPLACE INTO indexed_files VALUES (?,?,?)",
                         (rel, st.st_mtime, st.st_size))
        conn.commit()
        return done
    finally:
        conn.close()


def _indexing(repo_id):
    with _lock:
        worker = _threads.get(repo_id)
        return bool(worker and worker.is_alive())


def _background(repo):
    # Short batches: each refresh holds the write lock until its commit, and a
    # second writer waiting longer than the connect timeout gets "database is locked".
    def run():
        try:
            while refresh(repo, budget_files=1500, budget_s=2.0):
                pass
        except Exception:
            pass
        finally:
            _fresh_until[repo["id"]] = time.monotonic() + _FRESH_SECONDS

    with _lock:
        alive = _threads.get(repo["id"])
        if alive and alive.is_alive():
            return
        worker = threading.Thread(target=run, daemon=True)
        _threads[repo["id"]] = worker
        worker.start()


def find_symbol(repo, name, prefix="", background=True):
    name = (name or "").strip()
    if not name:
        return ('find_symbol needs a name in pattern, for example '
                '{"tool":"find_symbol","pattern":"PlanCard"}.')
    building = _indexing(repo["id"])
    changed = 0
    if not building and time.monotonic() >= _fresh_until.get(repo["id"], 0):
        changed = refresh(repo)
        if not changed:
            _fresh_until[repo["id"]] = time.monotonic() + _FRESH_SECONDS
    if background and not building and _incomplete.get(repo["id"]):
        _background(repo)
        building = _indexing(repo["id"])
    conn = _connect(repo["id"])
    try:
        rows = conn.execute(
            "SELECT s.path, s.line, s.kind, s.name, s.parent FROM symbols_fts f "
            "JOIN symbols s ON s.id = f.rowid WHERE symbols_fts MATCH ? LIMIT 2000",
            (_match_query(name),)).fetchall()
    finally:
        conn.close()
    if prefix:
        p = prefix.strip("/") + "/"
        rows = [r for r in rows if r[0].startswith(p)]
    rows.sort(key=lambda r: (r[3].lower() != name.lower(), len(r[0])))
    note = ("\n(The index is still being built, so some files are not in it yet. "
            "search_repo covers every file.)") if building else ""
    if not rows:
        return f"No symbol named '{name}' indexed yet. Try search_repo with that name.{note}"
    lines = [f"{r[0]}:{r[1]}  {r[2]}  {(r[4] + '.') if r[4] else ''}{r[3]}" for r in rows[:200]]
    if len(rows) > 200:
        lines.append(f"... {len(rows) - 200} more. Narrow with path.")
    return "\n".join(lines) + note


def outline(root, rel):
    """Parsed directly, so it works before the background index reaches this file."""
    from services.repositories import resolve_inside

    if not rel:
        return "outline needs a path."
    target = resolve_inside(root, rel)
    if not target.is_file():
        return f"No such file: {rel}."
    if target.stat().st_size > _OUTLINE_MAX_BYTES:
        return "That file is too large to outline. Use search_repo with path set to it."
    text = target.read_text(encoding="utf-8", errors="replace")
    smap = ASTParser().parse(text, rel)
    if not smap.symbols:
        return f"No symbols found in {rel} ({smap.total_lines} lines)."
    rows = [f"{s.start_line:6d}  {s.symbol_type.value:14s}  {s.full_path}" for s in smap.symbols]
    return f"{rel} ({smap.total_lines} lines)\n" + "\n".join(rows)
