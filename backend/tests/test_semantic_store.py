"""Vector store: SQLite rows, numpy ranking, cache signature."""
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
from services import semantic_store as store


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_DIR", tmp_path)  # never the real ~/.surgicalai
    store._cache.clear()
    c = store.connect("r1")
    yield c
    c.close()


def _unit(*xs):
    v = np.asarray(xs, dtype=np.float32)
    return v / np.linalg.norm(v)


def _row(start, name, vec, digest=None):
    return (start, start + 1, name, "function", digest or f"d-{name}", store.encode(vec))


def test_top_k_orders_by_similarity_and_keep_masks_rows():
    mat = np.vstack([_unit(1, 0, 0), _unit(0.9, 0.1, 0), _unit(0, 1, 0), _unit(0, 0, 1)]).astype(np.float16)
    q = _unit(1, 0.05, 0)
    assert [i for i, _ in store.top_k(mat, q, 4)] == [0, 1, 2, 3]
    assert [i for i, _ in store.top_k(mat, q, 2)] == [0, 1]
    keep = np.array([False, True, True, False])
    assert [i for i, _ in store.top_k(mat, q, 4, keep)] == [1, 2]
    assert store.top_k(mat, q, 3, np.array([False] * 4)) == []
    assert store.top_k(np.zeros((0, 0), dtype=np.float16), q, 3) == []
    assert store.top_k(mat, q, 0) == []


def test_top_k_works_across_block_boundaries(monkeypatch):
    monkeypatch.setattr(store, "_BLOCK", 4)
    rng = np.random.default_rng(1)
    mat = rng.normal(size=(11, 8)).astype(np.float32)
    mat /= np.linalg.norm(mat, axis=1, keepdims=True)
    q = mat[9].copy()
    assert store.top_k(mat.astype(np.float16), q, 1)[0][0] == 9


def test_float16_round_trip_keeps_the_ranking():
    vecs = [_unit(1, 0.2, 0), _unit(0.1, 1, 0.3), _unit(0, 0.2, 1)]
    mat = np.vstack([np.frombuffer(store.encode(v), dtype=np.float16) for v in vecs])
    for i, v in enumerate(vecs):
        assert store.top_k(mat, v, 1)[0][0] == i


def test_ensure_generation_clears_on_a_new_model_and_keeps_on_the_same(conn):
    store.ensure_generation(conn, "m1", 1)
    store.replace_file(conn, "a.py", 1.0, 10, [_row(1, "a", _unit(1, 0))])
    store.ensure_generation(conn, "m1", 1)
    assert store.chunk_count(conn) == 1
    store.ensure_generation(conn, "m2", 1)
    assert store.chunk_count(conn) == 0
    assert conn.execute("SELECT count(*) FROM files").fetchone()[0] == 0
    store.replace_file(conn, "a.py", 1.0, 10, [_row(1, "a", _unit(1, 0))])
    store.ensure_generation(conn, "m2", 2)          # chunking rules changed
    assert store.chunk_count(conn) == 0


def test_known_vectors_returns_stored_bytes_and_nothing_for_unknown(conn):
    vec = store.encode(_unit(1, 2))
    store.replace_file(conn, "a.py", 1.0, 1, [(1, 2, "a", "function", "dig", vec)])
    got = store.known_vectors(conn, ["dig", "nope", "dig"])
    assert got == {"dig": vec}
    many = [f"x{i}" for i in range(1200)] + ["dig"]      # crosses the 500-per-query batches
    assert store.known_vectors(conn, many) == {"dig": vec}
    assert store.known_vectors(conn, []) == {}


def test_replace_file_replaces_only_that_path(conn):
    store.replace_file(conn, "a.py", 1.0, 1, [_row(1, "a", _unit(1, 0)), _row(5, "a2", _unit(1, 1))])
    store.replace_file(conn, "b.py", 1.0, 1, [_row(1, "b", _unit(0, 1))])
    store.replace_file(conn, "a.py", 2.0, 2, [_row(1, "a_new", _unit(1, 0))])
    names = sorted(r[0] for r in conn.execute("SELECT name FROM chunks"))
    assert names == ["a_new", "b"]
    assert conn.execute("SELECT mtime, size FROM files WHERE path='a.py'").fetchone() == (2.0, 2)


def test_load_reuses_the_cache_until_a_write(conn, monkeypatch):
    store.replace_file(conn, "a.py", 1.0, 1, [_row(1, "a", _unit(1, 0))])
    m1, r1 = store.load("r1", conn)
    m2, r2 = store.load("r1", conn)
    assert m1 is m2 and r1 is r2
    store.replace_file(conn, "b.py", 1.0, 1, [_row(1, "b", _unit(0, 1))])
    m3, r3 = store.load("r1", conn)
    assert m3.shape[0] == 2 and [r[0] for r in r3] == ["a.py", "b.py"]


def test_load_sees_replaced_vectors_when_rowids_are_reused(conn):
    # Count + max(id) cannot tell these two states apart: INTEGER PRIMARY KEY reuses
    # the largest rowid after the newest rows are deleted, so (3, 3) before and after.
    for name in ("a", "b", "c"):
        store.replace_file(conn, f"{name}.py", 1.0, 1, [_row(1, name, _unit(1, 0))])
    before_sig = conn.execute("SELECT count(*), max(id) FROM chunks").fetchone()
    mat, _ = store.load("r1", conn)
    assert np.allclose(mat[2].astype(np.float32), _unit(1, 0), atol=1e-3)

    store.replace_file(conn, "c.py", 2.0, 1, [_row(1, "c", _unit(0, 1), digest="d-c2")])
    assert conn.execute("SELECT count(*), max(id) FROM chunks").fetchone() == before_sig
    mat2, _ = store.load("r1", conn)
    assert np.allclose(mat2[2].astype(np.float32), _unit(0, 1), atol=1e-3)


def test_a_recreated_database_does_not_reuse_a_stale_cached_matrix(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_DIR", tmp_path)
    store._cache.clear()
    c = store.connect("r9")
    store.replace_file(c, "a.py", 1.0, 1, [_row(1, "a", _unit(1, 0))])
    store.load("r9", c)
    c.close()
    for p in tmp_path.glob("semantic-index/r9.db*"):
        p.unlink()                                  # remove_index, then the repo is indexed again
    c = store.connect("r9")
    store.replace_file(c, "z.py", 1.0, 1, [_row(1, "z", _unit(0, 1))])   # version is 1 again
    mat, rows = store.load("r9", c)
    c.close()
    assert [r[0] for r in rows] == ["z.py"]


def test_forget_and_empty_forget(conn):
    store.replace_file(conn, "a.py", 1.0, 1, [_row(1, "a", _unit(1, 0))])
    v = store.meta_get(conn, "version")
    store.forget(conn, [])
    assert store.meta_get(conn, "version") == v          # no-op does not invalidate the cache
    store.forget(conn, {"a.py"})
    assert store.chunk_count(conn) == 0 and store.meta_get(conn, "version") != v


def test_wal_mode_is_on(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    other = sqlite3.connect(str(store.db_path("r1")))
    try:
        store.replace_file(conn, "a.py", 1.0, 1, [_row(1, "a", _unit(1, 0))])
        assert other.execute("SELECT count(*) FROM chunks").fetchone()[0] == 1
    finally:
        other.close()
