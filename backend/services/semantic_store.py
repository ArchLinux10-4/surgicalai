"""Per-repo vector store: SQLite for rows, numpy for the search.

One database file per repo under DB_DIR/semantic-index so embedding writes never
contend with the symbol index (which showed `database is locked` under a long
write). WAL mode so a query never waits on an indexing commit; one transaction
per file keeps each write short.
"""
import sqlite3
import uuid

import numpy as np

import database

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime REAL NOT NULL, size INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY, path TEXT NOT NULL, start INTEGER NOT NULL, last INTEGER NOT NULL,
  name TEXT NOT NULL, kind TEXT NOT NULL, digest TEXT NOT NULL, vec BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS chunks_path ON chunks(path);
CREATE INDEX IF NOT EXISTS chunks_digest ON chunks(digest);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""
MAX_CHUNKS = 150_000       # float16 x 1024 dims is about 300 MB at this size; report the cap
_BLOCK = 16384
_cache = {}                # repo_id -> (signature, matrix, rows)


def db_path(repo_id):
    return database.DB_DIR / "semantic-index" / f"{repo_id}.db"


def connect(repo_id):
    path = db_path(repo_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(_SCHEMA)
    if not meta_get(conn, "epoch"):
        # Identifies this database file. If it is deleted and recreated, `version`
        # restarts at 0; the epoch keeps a stale cached matrix from matching.
        meta_set(conn, "epoch", uuid.uuid4().hex)
        conn.commit()
    return conn


def meta_get(conn, key, default=""):
    row = conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
    return row[0] if row else default


def meta_set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, str(value)))


def _bump(conn):
    """Every write bumps this; the in-memory matrix is reused only while it is unchanged.

    A row count plus max(id) is not enough: INTEGER PRIMARY KEY reuses the largest
    rowid after the newest rows are deleted, so replacing the last file's chunks
    leaves both numbers identical (checked: (3, 3) before and after).
    """
    meta_set(conn, "version", int(meta_get(conn, "version", "0") or 0) + 1)


def ensure_generation(conn, model, chunk_version):
    """Drop everything when the model or chunking rules changed. Vectors from two models are not comparable."""
    want = f"{model}|{chunk_version}"
    if meta_get(conn, "generation") != want:
        conn.execute("DELETE FROM chunks")
        conn.execute("DELETE FROM files")
        meta_set(conn, "generation", want)
        meta_set(conn, "capped", "")
        _bump(conn)
        conn.commit()


def chunk_count(conn):
    return conn.execute("SELECT count(*) FROM chunks").fetchone()[0]


def encode(vec):
    return np.asarray(vec, dtype=np.float32).astype(np.float16).tobytes()


def known_vectors(conn, digests):
    out = {}
    digests = list(set(digests))
    for i in range(0, len(digests), 500):
        part = digests[i:i + 500]
        q = ",".join("?" * len(part))
        for d, v in conn.execute(f"SELECT digest, vec FROM chunks WHERE digest IN ({q})", part):
            out[d] = v
    return out


def replace_file(conn, rel, mtime, size, rows):
    """rows: (start, last, name, kind, digest, vec_bytes). One short transaction."""
    conn.execute("DELETE FROM chunks WHERE path = ?", (rel,))
    conn.executemany(
        "INSERT INTO chunks(path, start, last, name, kind, digest, vec) VALUES (?,?,?,?,?,?,?)",
        [(rel, *r) for r in rows])
    conn.execute("INSERT OR REPLACE INTO files VALUES (?,?,?)", (rel, mtime, size))
    _bump(conn)
    conn.commit()


def forget(conn, paths):
    paths = list(paths)
    if not paths:
        return
    for p in paths:
        conn.execute("DELETE FROM chunks WHERE path = ?", (p,))
        conn.execute("DELETE FROM files WHERE path = ?", (p,))
    _bump(conn)
    conn.commit()


def load(repo_id, conn):
    """(matrix float16 [n, dim], rows). Cached until the store's version changes."""
    sig = f"{meta_get(conn, 'epoch')}:{meta_get(conn, 'version', '0')}"
    hit = _cache.get(repo_id)
    if hit and hit[0] == sig:
        return hit[1], hit[2]
    rows, vecs = [], []
    for path, start, last, name, kind, vec in conn.execute(
            "SELECT path, start, last, name, kind, vec FROM chunks ORDER BY id"):
        rows.append((path, start, last, name, kind))
        vecs.append(np.frombuffer(vec, dtype=np.float16))
    mat = np.vstack(vecs) if vecs else np.zeros((0, 0), dtype=np.float16)
    _cache[repo_id] = (sig, mat, rows)
    return mat, rows


def top_k(mat, q, k, keep=None):
    n = mat.shape[0]
    if n == 0 or k <= 0:
        return []
    scores = np.empty(n, dtype=np.float32)
    for i in range(0, n, _BLOCK):
        scores[i:i + _BLOCK] = mat[i:i + _BLOCK].astype(np.float32) @ q
    if keep is not None:
        scores[~keep] = -np.inf
    k = min(k, n)
    idx = np.argpartition(-scores, k - 1)[:k]
    idx = idx[np.argsort(-scores[idx])]
    return [(int(i), float(scores[i])) for i in idx if np.isfinite(scores[i])]
