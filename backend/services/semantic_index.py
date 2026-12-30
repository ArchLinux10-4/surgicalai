"""Semantic code search for the Mac app: index an open folder, answer by meaning.

Chunks come from the symbol parser, vectors from the Ollama that ships with the app,
storage is services.semantic_store. Everything is off until the user turns it on
(`semantic_search_enabled`). Code and queries never leave this machine, and are
never logged: only counts and states are.
"""
import os
import threading
import time

import httpx
import numpy as np

import database
from database import get_setting
from services import semantic_store as store
from services.ast_parser import ASTParser, detect_language
from services.limits import REPO_SEARCH_MAX_CHARS
from services.offline.bundled_ollama import ensure_started
from services.offline.local_only import is_local_url
from services.offline.offline_client import ollama_connect_url
from services.semantic_chunks import CHUNK_VERSION, chunk_file
from services.semantic_models import DEFAULT_EMBED_MODEL, embed_model, is_installed

_SKIP = {"plaintext", "json", "yaml", "markdown"}      # same set as repo_symbols
_threads, _cancel, _lock = {}, set(), threading.Lock()
_dirty = set()   # repo ids asked to index again while a worker was busy; guarded by _lock
BATCH_TEXTS, BATCH_CHARS, EMBED_TIMEOUT_S = 16, 40_000, 120
# A chunk is at most MAX_CHARS (3000) plus a short header, well under 2K tokens. Without
# this Ollama sizes the model for its full 32K context: qwen3-embedding:0.6b (639 MB of
# weights) was measured resident at 4.8 GB, which starves the chat model on a small Mac.
EMBED_NUM_CTX = 2048
_TIMEOUTS = {"ReadTimeout", "ConnectTimeout", "WriteTimeout", "PoolTimeout", "TimeoutException"}
_MAX_PARSE_BYTES = 2_000_000


def enabled():
    return str(get_setting("semantic_search_enabled", "false")).lower() == "true"


def model_id():
    return embed_model(get_setting("semantic_embed_model", DEFAULT_EMBED_MODEL)) or embed_model(DEFAULT_EMBED_MODEL)


def ollama_base():
    return ollama_connect_url(get_setting("ollama_base_url", "http://localhost:11434"))


class EmbedError(Exception):
    """Carries only an exception class name, never text or code."""


def _embed_call(texts, model):
    """List of float vectors, one per text. Raises EmbedError. The single seam tests replace."""
    if not is_local_url(get_setting("ollama_base_url", "http://localhost:11434")):
        raise EmbedError("remote_ollama_url")  # code must not leave this machine
    base = ollama_base()
    try:
        r = httpx.post(f"{base}/api/embed",
                       json={"model": model.id, "input": texts, "keep_alive": "30m",
                             "options": {"num_ctx": EMBED_NUM_CTX}},
                       timeout=EMBED_TIMEOUT_S)
        r.raise_for_status()
        vecs = r.json().get("embeddings") or []
    except Exception as exc:
        raise EmbedError(type(exc).__name__) from exc
    if len(vecs) != len(texts):
        raise EmbedError("count_mismatch")
    return vecs


def _embed_adaptive(texts, model):
    """One call; on a timeout, split the batch and try the halves. A slow Mac that cannot
    finish 16 chunks in EMBED_TIMEOUT_S can usually finish 8, 4 or 1, so a timeout only
    becomes an error when a single chunk cannot be embedded."""
    try:
        return _embed_call(texts, model)
    except EmbedError as exc:
        if str(exc) not in _TIMEOUTS or len(texts) < 2:
            raise
        mid = len(texts) // 2
        return _embed_adaptive(texts[:mid], model) + _embed_adaptive(texts[mid:], model)


def embed(texts, model, *, query=False):
    """Unit-length float32 vectors, so cosine similarity is a plain dot product."""
    prefix = model.query_prefix if query else model.doc_prefix
    out = []
    batch, size = [], 0

    def flush():
        nonlocal batch, size
        if batch:
            out.extend(_embed_adaptive([prefix + t for t in batch], model))
            batch, size = [], 0

    for t in texts:
        if batch and (len(batch) >= BATCH_TEXTS or size + len(t) > BATCH_CHARS):
            flush()
        batch.append(t)
        size += len(t)
    flush()
    arr = np.asarray(out, dtype=np.float32)
    if arr.size == 0:
        return arr.reshape(0, 0)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    return arr / np.where(norms == 0, 1, norms)


# .mjs and .cjs are not in LANGUAGE_MAP (only .js is), so detect_language returns
# "plaintext" and they would be skipped, hiding the whole Electron shell. They parse
# as .js here only; ASTParser behaviour elsewhere is unchanged.
_JS_ALIASES = (".mjs", ".cjs")


def _parse_name(rel):
    """The name ASTParser sees. .mjs/.cjs parse as .js; nothing else changes."""
    return rel[:-4] + ".js" if rel.lower().endswith(_JS_ALIASES) else rel


def _indexable(rel):
    return detect_language(_parse_name(rel)) not in _SKIP


def _progress(conn, state, todo):
    store.meta_set(conn, "state", state)
    store.meta_set(conn, "todo", todo)
    conn.commit()


def _state(repo_id):
    conn = store.connect(repo_id)
    try:
        return store.meta_get(conn, "state")
    finally:
        conn.close()


def _installed(base, model):
    try:
        tags = httpx.get(f"{base}/api/tags", timeout=3).json().get("models", [])
    except Exception:
        return False
    return is_installed(model.id, [m.get("name", "") for m in tags])


def cancel(repo_id):
    """Stop a running index before its files are deleted; connect() would recreate them."""
    _cancel.add(repo_id)
    worker = _threads.get(repo_id)
    if worker and worker.is_alive():
        worker.join(timeout=5)


def run_index(repo, *, budget_s=None):
    """Index changed files. Returns True when nothing is left to do, False on a budget stop,
    a cancel, or an embedding error (state is then 'indexing' or 'error')."""
    from services.repo_tools import _all_files

    model = model_id()
    root, rid = repo["root_path"], repo["id"]
    if rid in _cancel:
        return False       # before connect(): that would recreate a database being deleted
    if not os.path.isdir(root):
        return True        # a missing folder lists zero files; it must not wipe the index
    conn = store.connect(rid)
    try:
        store.ensure_generation(conn, model.id, CHUNK_VERSION)
        if store.meta_get(conn, "state") == "error":
            store.meta_set(conn, "state", "indexing")
            conn.commit()
        paths, total = _all_files(root, "")
        todo = [p for p in paths if _indexable(p)]
        known = {p: (m, s) for p, m, s in conn.execute("SELECT path, mtime, size FROM files")}
        if total <= len(paths):
            # Only forget files when the list was complete; a truncated list would
            # otherwise delete everything past the cut.
            store.forget(conn, set(known) - set(todo))
        if store.chunk_count(conn) < store.MAX_CHUNKS:
            store.meta_set(conn, "capped", "")
        parser, started, begun = ASTParser(), time.monotonic(), False
        for rel in todo:
            if rid in _cancel or not enabled():
                return False
            if budget_s and time.monotonic() - started > budget_s:
                _progress(conn, "indexing", len(todo))
                return False
            if store.chunk_count(conn) >= store.MAX_CHUNKS:
                store.meta_set(conn, "capped", "1")
                break
            full = os.path.join(root, rel)
            try:
                st = os.stat(full)
            except OSError:
                continue
            if known.get(rel) == (st.st_mtime, st.st_size):
                continue
            if not begun:
                # There is real work: say so from the first batch, not only at a budget stop.
                begun = True
                _progress(conn, "indexing", len(todo))
            chunks = []
            if st.st_size <= _MAX_PARSE_BYTES:
                try:
                    with open(full, encoding="utf-8", errors="replace") as fh:
                        source = fh.read()
                    chunks = chunk_file(rel, source, parser.parse(source, _parse_name(rel)).symbols)
                except Exception:
                    chunks = []
            have = store.known_vectors(conn, [c.digest for c in chunks])
            fresh = [c for c in chunks if c.digest not in have]
            vecs = embed([c.text for c in fresh], model) if fresh else []
            byd = {c.digest: store.encode(v) for c, v in zip(fresh, vecs)}
            byd.update(have)
            rows = [(c.start, c.last, c.name, c.kind, c.digest, byd[c.digest]) for c in chunks]
            store.replace_file(conn, rel, st.st_mtime, st.st_size, rows)
        _progress(conn, "ready", len(todo))
        return True
    except EmbedError as exc:
        store.meta_set(conn, "state", "error")
        store.meta_set(conn, "error", str(exc))
        conn.commit()
        return False
    finally:
        conn.close()


def start_indexing(repo):
    """One background thread per repo. Short and resumable: a quit just resumes from `files`.

    A call that lands while a worker is busy is remembered in `_dirty`, and the worker makes
    one more pass before it exits. Without that, a file written after the worker had already
    passed it would wait for the next search. A worker that has decided to exit is flagged
    `sai_exiting`; a call that lands then gets a fresh worker instead of trusting a thread
    that is about to die."""
    if not enabled():
        return False
    rid = repo["id"]
    with _lock:
        alive = _threads.get(rid)
        if alive and alive.is_alive() and not getattr(alive, "sai_exiting", False):
            _dirty.add(rid)
            return True
        _dirty.discard(rid)          # a fresh worker scans everything written so far
        _cancel.discard(rid)
        t = threading.Thread(target=_background, args=(repo,), daemon=True)
        _threads[rid] = t
        t.start()
        return True


def _mark_error(repo_id, reason):
    try:
        conn = store.connect(repo_id)
        try:
            store.meta_set(conn, "state", "error")
            store.meta_set(conn, "error", reason)
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def _flag_exiting():
    """Call with _lock held. Tells start_indexing this worker takes no further pass."""
    threading.current_thread().sai_exiting = True


def _background(repo):
    rid = repo["id"]
    try:
        if not ensure_started(ollama_base()):
            return
        while True:
            if run_index(repo, budget_s=20.0):
                with _lock:
                    if rid not in _dirty:
                        _flag_exiting()      # same lock hold as the check: no gap for a notify
                        return
                    _dirty.discard(rid)
                continue                      # something was written meanwhile: one more pass
            if rid in _cancel or not enabled():
                return
            if _state(rid) == "error":
                return
    except Exception as exc:
        _mark_error(rid, type(exc).__name__)
    finally:
        with _lock:
            _flag_exiting()


def search(repo, query, prefix="", limit=10):
    """Never raises; always says what state the index is in."""
    query = (query or "").strip()
    if not query:
        return 'semantic_search needs a query, for example {"tool":"semantic_search","query":"where are failed payments retried"}.'
    if not enabled():
        return ("Semantic search is turned off. The user can turn it on in Settings, Models. "
                "Use search_repo and find_symbol meanwhile.")
    try:
        return _search(repo, query, prefix, limit)
    except Exception as exc:
        return f"Semantic search failed ({type(exc).__name__}). Use search_repo meanwhile."


def _search(repo, query, prefix, limit):
    limit = max(1, int(limit or 10))
    model = model_id()
    base = ollama_base()
    if not ensure_started(base):
        return "Semantic search needs the local Ollama app, which is not running. Use search_repo meanwhile."
    if not _installed(base, model):
        return (f"The embedding model {model.id} is not downloaded yet. The user can download it in "
                "Settings, Models. Use search_repo meanwhile.")
    start_indexing(repo)
    conn = store.connect(repo["id"])
    try:
        mat, rows = store.load(repo["id"], conn)
        state = store.meta_get(conn, "state")
        todo = store.meta_get(conn, "todo", "?")
        capped = store.meta_get(conn, "capped") == "1"
        indexed = conn.execute("SELECT count(*) FROM files").fetchone()[0]
    finally:
        conn.close()
    if not rows:
        return ("The semantic index is still being built for this folder, nothing is searchable yet. "
                f"Files indexed so far: {indexed} of {todo}. Use search_repo meanwhile.")
    try:
        q = embed([query], model, query=True)[0]
    except EmbedError:
        return "Semantic search could not reach the embedding model right now. Use search_repo."
    if mat.shape[1] != q.shape[0]:
        return ("The semantic index is being rebuilt for a different embedding model, "
                "nothing is searchable yet. Use search_repo meanwhile.")
    keep = None
    p = (prefix or "").strip().strip("/")
    if p:
        keep = np.array([r[0] == p or r[0].startswith(p + "/") for r in rows])
    hits = store.top_k(mat, q, limit * 4, keep)
    blocks, seen = [], set()
    root = repo["root_path"]
    for i, score in hits:
        path, start, last, name, kind = rows[i]
        key = (path, name or start)          # overlapping windows of one symbol show once
        if key in seen:
            continue
        seen.add(key)
        blocks.append(_format_hit(root, path, start, last, name, kind, score))
        if len(blocks) >= limit:
            break
    # State, not thread liveness: a search over a finished index starts a no-op run
    # that is "alive" for a moment, and that must not read as "still building".
    status = ", still building" if state == "indexing" else ""
    if state == "error":
        status = ", stopped: embedding error"
    if capped:
        status += f", capped at {store.MAX_CHUNKS} chunks"
    footer = (f"\nIndex: {indexed} of {todo} files, {len(rows)} chunks{status}. "
              "Matches are by meaning, so confirm with read_repo_file or search_repo.")
    text = "\n\n".join(blocks) if blocks else "No semantic matches in that path."
    return text[:REPO_SEARCH_MAX_CHARS - len(footer)] + footer


def _format_hit(root, path, start, last, name, kind, score):
    """Header line plus the first three non-blank lines, read from disk now.

    Chunk text is not stored, which keeps the index small and code out of it.
    """
    head = f"{path}:{start}-{last}  {kind} {name}".rstrip() + f"  ({score:.2f})"
    try:
        with open(os.path.join(root, path), encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()[start - 1:last]
    except OSError:
        return head
    preview = [ln for ln in lines if ln.strip()][:3]
    return head + "".join(f"\n    {ln[:200]}" for ln in preview)


# --- used by the settings routes and the folder-open trigger -----------------

def _user_repos(user_id):
    """id, name, root_path of the user's open folders. A plain SELECT: list_repositories()
    runs several git subprocesses per folder (including `git status`), and the status
    route is polled every 3 seconds."""
    if not user_id:
        return []
    with database.get_db_ctx() as conn:
        rows = conn.execute(
            "SELECT id, name, root_path FROM repositories WHERE user_id = ? AND removed_at IS NULL",
            (user_id,)).fetchall()
    return [{"id": r["id"], "name": r["name"] or "", "root_path": r["root_path"] or ""} for r in rows]


def status_for_user(user_id):
    out = []
    for repo in _user_repos(user_id):
        if not repo["root_path"] or not os.path.isdir(repo["root_path"]):
            continue
        entry = {"id": repo["id"], "name": repo["name"], "state": "none",
                 "indexed": 0, "todo": 0, "chunks": 0}
        if store.db_path(repo["id"]).exists():       # a status call never creates databases
            conn = store.connect(repo["id"])
            try:
                entry["state"] = store.meta_get(conn, "state") or "none"
                entry["indexed"] = conn.execute("SELECT count(*) FROM files").fetchone()[0]
                entry["todo"] = int(store.meta_get(conn, "todo", "0") or 0)
                entry["chunks"] = store.chunk_count(conn)
            finally:
                conn.close()
        worker = _threads.get(repo["id"])
        if worker and worker.is_alive() and entry["state"] in ("none", "ready"):
            entry["state"] = "indexing"
        out.append(entry)
    return out


def start_for_user(user_id):
    started = 0
    for repo in _user_repos(user_id):
        if repo["root_path"] and os.path.isdir(repo["root_path"]):
            started += 1 if start_indexing(repo) else 0
    return started


def maybe_start(user_id, repo_id):
    """Best effort, never raises. A no-op unless the user turned semantic search on."""
    try:
        if not enabled():
            return False
        from services.repositories import get_owned
        row = get_owned(user_id, repo_id)
        if not row or not row.get("root_path") or not os.path.isdir(row["root_path"]):
            return False
        return start_indexing({"id": row["id"], "root_path": row["root_path"], "name": row.get("name") or ""})
    except Exception:
        return False


def notify_repo_files_changed(*, repo=None, session_id="", user_id=""):
    """Kick an incremental index pass after files were written. Best effort, never raises.
    A no-op unless the user turned semantic search on."""
    try:
        if not enabled():
            return False
        row = repo
        if not row or not row.get("id") or not row.get("root_path"):
            if not session_id:
                return False
            from services.repositories import repository_for_session
            row = repository_for_session(session_id)
        if not row or row.get("missing") or not row.get("id") or not row.get("root_path"):
            return False
        if not os.path.isdir(row["root_path"]):
            return False
        if user_id and row.get("user_id") and row["user_id"] != user_id:
            return False
        return start_indexing({"id": row["id"], "root_path": row["root_path"],
                               "name": row.get("name") or ""})
    except Exception:
        return False
