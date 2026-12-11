"""Semantic index: indexing, reuse, honest states, ranking. A fake embedder stands in for Ollama."""
import os
import re
import sqlite3
import sys
import zlib
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
from services import semantic_index as sx
from services import semantic_store as store
from services.semantic_models import embed_model

DIM = 64
M_QWEN = embed_model("qwen3-embedding:0.6b")
M_NOMIC = embed_model("nomic-embed-text")


class Fake:
    """Bag-of-words hashed into 64 dims: sharing words means a higher cosine."""

    def __init__(self):
        self.calls = []            # list of (model_id, [texts])
        self.fail = False

    def __call__(self, texts, model):
        if self.fail:
            raise sx.EmbedError("ConnectError")
        self.calls.append((model.id, list(texts)))
        out = []
        for t in texts:
            v = np.zeros(DIM, dtype=np.float32)
            for w in re.findall(r"[a-z]+", t.lower()):
                v[zlib.crc32(w.encode()) % DIM] += 1.0
            out.append(v.tolist())
        return out

    @property
    def texts(self):
        return [t for _m, ts in self.calls for t in ts]


FILES = {
    "src/payments/retry.py": (
        "def retry_failed_payments(order):\n"
        "    # charge the card again when the payment failed\n"
        "    return charge_again(order)\n"),
    "src/auth/login.py": (
        "def verify_password(user, password):\n"
        "    # compare the hash of the supplied secret\n"
        "    return user.hash == make_hash(password)\n"),
    "src/ui/render.py": (
        "def draw_widget(canvas):\n"
        "    # paint rectangles onto the canvas\n"
        "    canvas.rect(0, 0, 10, 10)\n"),
}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_DIR", tmp_path / "state")  # never the real ~/.surgicalai
    store._cache.clear()
    sx._threads.clear()
    sx._cancel.clear()
    sx._dirty.clear()
    root = tmp_path / "proj"
    for rel, body in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    fake = Fake()
    monkeypatch.setattr(sx, "_embed_call", fake)
    monkeypatch.setattr(sx, "enabled", lambda: True)
    monkeypatch.setattr(sx, "model_id", lambda: M_QWEN)
    monkeypatch.setattr(sx, "ensure_started", lambda base, **k: True)
    monkeypatch.setattr(sx, "_installed", lambda base, model: True)
    repo = {"id": "r1", "root_path": str(root), "name": "proj"}
    real_start = sx.start_indexing
    started = []
    # search() resumes indexing in the background; keep threads out of the search tests.
    monkeypatch.setattr(sx, "start_indexing", lambda r: started.append(r["id"]) or True)
    return {"repo": repo, "root": root, "fake": fake, "mp": monkeypatch,
            "real_start": real_start, "started": started}


def _db(repo_id="r1"):
    return sqlite3.connect(str(store.db_path(repo_id)))


def _count(sql, repo_id="r1"):
    c = _db(repo_id)
    try:
        return c.execute(sql).fetchone()[0]
    finally:
        c.close()


def test_the_right_chunk_ranks_first(env):
    assert sx.run_index(env["repo"]) is True
    out = sx.search(env["repo"], "retry failed payments")
    assert out.splitlines()[0].startswith("src/payments/retry.py:1-3  function retry_failed_payments")
    out2 = sx.search(env["repo"], "paint rectangles on the canvas")
    assert out2.splitlines()[0].startswith("src/ui/render.py")
    assert "def retry_failed_payments" in out or "retry_failed_payments" in out
    assert "Index: 3 of 3 files, 3 chunks." in out


def test_documents_and_queries_carry_their_prefixes(env):
    env["mp"].setattr(sx, "model_id", lambda: M_NOMIC)
    sx.run_index(env["repo"])
    docs = env["fake"].texts
    assert docs and all(t.startswith("search_document: ") for t in docs)
    sx.search(env["repo"], "retry failed payments")
    assert env["fake"].texts[-1] == "search_query: retry failed payments"
    # qwen: no document prefix, an instruction on the query
    env["fake"].calls.clear()
    env["mp"].setattr(sx, "model_id", lambda: M_QWEN)
    sx.run_index(env["repo"])
    assert not any(t.startswith("search_document") for t in env["fake"].texts)
    sx.search(env["repo"], "x y")
    assert env["fake"].texts[-1].startswith("Instruct: ") and env["fake"].texts[-1].endswith("Query: x y")


def test_a_second_run_embeds_nothing_and_an_edit_embeds_only_the_changed_chunk(env):
    sx.run_index(env["repo"])
    first = len(env["fake"].texts)
    assert first == 3
    env["fake"].calls.clear()
    assert sx.run_index(env["repo"]) is True
    assert env["fake"].calls == []

    # Two functions in one file; touch only the second.
    p = env["root"] / "src" / "two.py"
    p.write_text("def alpha():\n    return 'one'\n\ndef beta():\n    return 'two'\n", encoding="utf-8")
    sx.run_index(env["repo"])
    env["fake"].calls.clear()
    p.write_text("def alpha():\n    return 'one'\n\ndef beta():\n    return 'changed'\n", encoding="utf-8")
    os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 10))
    sx.run_index(env["repo"])
    assert len(env["fake"].texts) == 1                 # alpha is reused by digest
    assert "changed" in env["fake"].texts[0] and "beta" in env["fake"].texts[0]


def test_changing_the_model_clears_old_vectors_before_indexing(env):
    sx.run_index(env["repo"])
    old = _count("SELECT count(*) FROM chunks")
    env["fake"].calls.clear()
    env["mp"].setattr(sx, "model_id", lambda: M_NOMIC)
    sx.run_index(env["repo"])
    # Everything re-embedded with the new model, none reused from the old one.
    assert {m for m, _ in env["fake"].calls} == {"nomic-embed-text"}
    assert len(env["fake"].texts) == old
    c = _db()
    try:
        assert store.meta_get(c, "generation").startswith("nomic-embed-text|")
    finally:
        c.close()


def test_a_deleted_file_loses_its_rows_and_a_truncated_list_deletes_nothing(env):
    sx.run_index(env["repo"])
    import services.repo_tools as rt
    full = rt._all_files
    env["mp"].setattr(rt, "_all_files", lambda root, prefix, limit=0: (["src/auth/login.py"], 5))
    sx.run_index(env["repo"])
    assert _count("SELECT count(*) FROM files") == 3                   # untouched: list was partial
    env["mp"].setattr(rt, "_all_files", full)
    os.remove(env["root"] / "src" / "ui" / "render.py")
    sx.run_index(env["repo"])
    assert _count("SELECT count(*) FROM chunks WHERE path='src/ui/render.py'") == 0
    assert _count("SELECT count(*) FROM files") == 2
    assert "render.py" not in sx.search(env["repo"], "paint canvas")


def test_disabled_returns_the_off_text_and_never_embeds(env):
    env["mp"].setattr(sx, "enabled", lambda: False)
    out = sx.search(env["repo"], "anything")
    assert out.startswith("Semantic search is turned off.")
    assert env["fake"].calls == []
    assert env["real_start"](env["repo"]) is False
    assert sx.run_index(env["repo"]) is False and env["fake"].calls == []


def test_missing_prerequisites_are_reported_not_hidden(env):
    sx.run_index(env["repo"])
    env["fake"].calls.clear()
    env["mp"].setattr(sx, "_installed", lambda base, model: False)
    out = sx.search(env["repo"], "retry")
    assert out.startswith("The embedding model qwen3-embedding:0.6b is not downloaded yet.")
    env["mp"].setattr(sx, "_installed", lambda base, model: True)
    env["mp"].setattr(sx, "ensure_started", lambda base, **k: False)
    assert sx.search(env["repo"], "retry").startswith("Semantic search needs the local Ollama app")
    assert env["fake"].calls == []


def test_an_empty_index_says_it_is_still_building(env):
    out = sx.search(env["repo"], "retry failed payments")
    assert out.startswith("The semantic index is still being built for this folder, nothing is searchable yet.")
    assert "Files indexed so far: 0 of ?" in out


def test_a_partial_index_answers_and_says_still_building(env):

    class Clock:
        n = -1

        @staticmethod
        def monotonic():
            Clock.n += 1
            return float(Clock.n)

    env["mp"].setattr(sx, "time", Clock)
    assert sx.run_index(env["repo"], budget_s=1.5) is False          # stops after one file
    assert 0 < _count("SELECT count(*) FROM files") < 3
    out = sx.search(env["repo"], "retry failed payments paint canvas verify password")
    assert ", still building" in out
    assert "of 3 files" in out


def test_an_embedding_error_while_indexing_sets_error_and_does_not_raise(env):
    env["fake"].fail = True
    assert sx.run_index(env["repo"]) is False
    c = _db()
    try:
        assert store.meta_get(c, "state") == "error"
        assert store.meta_get(c, "error") == "ConnectError"
    finally:
        c.close()
    env["fake"].fail = False
    assert sx.run_index(env["repo"]) is True                          # recovers on the next run
    c = _db()
    try:
        assert store.meta_get(c, "state") == "ready"
    finally:
        c.close()


def test_an_embedding_error_during_a_query_is_reported(env):
    sx.run_index(env["repo"])
    env["fake"].fail = True
    assert sx.search(env["repo"], "retry").startswith("Semantic search could not reach the embedding model")


def test_a_path_prefix_restricts_results(env):
    sx.run_index(env["repo"])
    out = sx.search(env["repo"], "retry failed payments", prefix="src/ui")
    assert "src/ui/render.py" in out and "retry.py" not in out
    assert "No semantic matches in that path." in sx.search(env["repo"], "x", prefix="nowhere")


def test_overlapping_windows_of_one_symbol_show_once(env):
    body = "def long_task():\n" + "".join(f"    step_{i} = 'unique_word_{i}'\n" for i in range(150))
    (env["root"] / "src" / "long.py").write_text(body, encoding="utf-8")
    sx.run_index(env["repo"])
    assert _count("SELECT count(*) FROM chunks WHERE name='long_task'") >= 3
    out = sx.search(env["repo"], "long task step unique word", limit=10)
    assert out.count("function long_task") == 1


def test_mjs_files_are_indexed_and_found(env):
    p = env["root"] / "desktop" / "server.mjs"
    p.parent.mkdir()
    p.write_text("export function startBackend(port) {\n  return spawnPython(port);\n}\n", encoding="utf-8")
    sx.run_index(env["repo"])
    assert _count("SELECT count(*) FROM chunks WHERE path='desktop/server.mjs'") == 1
    assert sx.search(env["repo"], "startBackend spawnPython").splitlines()[0].startswith("desktop/server.mjs")


def test_a_missing_folder_leaves_every_row_in_place(env):
    sx.run_index(env["repo"])
    before = _count("SELECT count(*) FROM chunks")
    gone = dict(env["repo"], root_path=env["repo"]["root_path"] + "-unmounted")
    assert sx.run_index(gone) is True
    assert _count("SELECT count(*) FROM chunks") == before == 3
    assert _count("SELECT count(*) FROM files") == 3


def test_the_chunk_cap_stops_indexing_and_is_reported(env):
    env["mp"].setattr(store, "MAX_CHUNKS", 2)
    assert sx.run_index(env["repo"]) is True
    assert _count("SELECT count(*) FROM chunks") == 2
    assert "capped at 2 chunks" in sx.search(env["repo"], "retry failed payments")


def test_cancel_stops_run_index(env):
    sx._cancel.add("r1")
    assert sx.run_index(env["repo"]) is False
    assert env["fake"].calls == []


def test_background_thread_runs_to_ready_and_start_is_idempotent(env):
    assert env["real_start"](env["repo"]) is True
    assert env["real_start"](env["repo"]) is True            # second call joins the same thread
    worker = sx._threads["r1"]
    worker.join(timeout=20)
    assert not worker.is_alive()
    assert _count("SELECT count(*) FROM chunks") == 3
    assert sx._state("r1") == "ready"


def test_background_failure_marks_error_instead_of_leaving_indexing(env):
    def boom(repo, **k):
        raise RuntimeError("disk on fire")
    env["mp"].setattr(sx, "run_index", boom)
    env["mp"].setattr(sx, "cancel", sx.cancel)
    sx._background(env["repo"])
    assert sx._state("r1") == "error"


def test_a_search_under_a_changed_embedding_dimension_does_not_crash(env):
    sx.run_index(env["repo"])
    env["mp"].setattr(sx, "_embed_call", lambda texts, model: [[1.0, 0.0, 0.0] for _ in texts])
    out = sx.search(env["repo"], "retry")
    assert "being rebuilt for a different embedding model" in out
    assert sx.search(env["repo"], "   ").startswith("semantic_search needs a query")


def test_a_search_over_a_finished_index_does_not_claim_it_is_building(env):
    import threading
    sx.run_index(env["repo"])
    gate = threading.Event()
    alive = threading.Thread(target=gate.wait, daemon=True)     # a no-op resume that is still "alive"
    alive.start()
    sx._threads["r1"] = alive
    try:
        out = sx.search(env["repo"], "retry failed payments")
    finally:
        gate.set()
        alive.join()
    assert "still building" not in out
    assert env["started"] == ["r1"]          # search still resumes indexing for freshness


def test_search_never_raises(env):
    sx.run_index(env["repo"])
    env["mp"].setattr(store, "load", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert sx.search(env["repo"], "retry").startswith("Semantic search failed (RuntimeError)")


def test_remove_index_stops_a_running_index_first_and_deletes_the_files(env):
    from services.repo_symbols import remove_index
    sx.run_index(env["repo"])
    assert store.db_path("r1").exists()
    remove_index("r1")
    assert "r1" in sx._cancel                      # the worker is told to stop before the unlink
    assert not store.db_path("r1").exists()
    # A cancelled repo cannot recreate its database through run_index.
    assert sx.run_index(env["repo"]) is False
    assert not store.db_path("r1").exists()


# --- slow or small Macs: request shape and timeout handling -------------------------

class _Resp:
    def __init__(self, body, status=200):
        self._body, self.status_code = body, status

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx
            raise httpx.HTTPStatusError("bad", request=None, response=None)

    def json(self):
        return self._body


def test_the_real_request_caps_the_context_so_the_embedder_stays_small(env, monkeypatch):
    sent = {}

    def post(url, json=None, timeout=None):
        sent.update(url=url, json=json, timeout=timeout)
        return _Resp({"embeddings": [[1.0, 0.0] for _ in json["input"]]})

    monkeypatch.undo()                       # use the real _embed_call, not the fixture's fake
    import httpx
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(sx, "ollama_base", lambda: "http://127.0.0.1:11434")
    out = sx._embed_call(["a", "b"], M_QWEN)
    assert out == [[1.0, 0.0], [1.0, 0.0]]
    assert sent["url"] == "http://127.0.0.1:11434/api/embed"
    assert sent["json"]["model"] == "qwen3-embedding:0.6b" and sent["json"]["input"] == ["a", "b"]
    assert sent["json"]["options"] == {"num_ctx": 2048}     # not Ollama's 32K default
    assert sent["json"]["keep_alive"] == "30m" and sent["timeout"] == sx.EMBED_TIMEOUT_S


def test_real_request_errors_become_embed_errors_with_only_a_class_name(env, monkeypatch):
    import httpx
    monkeypatch.undo()
    monkeypatch.setattr(sx, "ollama_base", lambda: "http://127.0.0.1:11434")
    monkeypatch.setattr(httpx, "post", lambda *a, **k: (_ for _ in ()).throw(httpx.ReadTimeout("secret code here")))
    with pytest.raises(sx.EmbedError) as exc:
        sx._embed_call(["def secret(): pass"], M_QWEN)
    assert str(exc.value) == "ReadTimeout" and "secret" not in str(exc.value)
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp({"embeddings": [[1.0]]}))
    with pytest.raises(sx.EmbedError) as exc:
        sx._embed_call(["a", "b"], M_QWEN)
    assert str(exc.value) == "count_mismatch"


def test_a_timeout_splits_the_batch_and_keeps_the_order(env):
    seen = []

    def slow(texts, model):                  # a machine that can only do 2 chunks per call
        seen.append(len(texts))
        if len(texts) > 2:
            raise sx.EmbedError("ReadTimeout")
        return [[float(t.split("-")[1]), 1.0] for t in texts]

    env["mp"].setattr(sx, "_embed_call", slow)
    texts = [f"t-{i}" for i in range(11)]
    out = sx.embed(texts, M_QWEN)
    assert out.shape == (11, 2)
    # Order survives the splitting: the first component is the chunk number, normalised.
    ratios = out[:, 0] / out[:, 1]
    assert [round(float(r)) for r in ratios] == list(range(11))
    assert max(s for s in seen if s <= 2) == 2 and seen[0] == 11


def test_a_single_chunk_that_times_out_is_an_error_and_other_errors_are_not_retried(env):
    calls = []

    def always_slow(texts, model):
        calls.append(len(texts))
        raise sx.EmbedError("ReadTimeout")

    env["mp"].setattr(sx, "_embed_call", always_slow)
    with pytest.raises(sx.EmbedError):
        sx.embed(["a", "b", "c"], M_QWEN)
    assert calls == [3, 1]                    # split once, the first single chunk failed, stop

    calls.clear()

    def refused(texts, model):
        calls.append(len(texts))
        raise sx.EmbedError("ConnectError")

    env["mp"].setattr(sx, "_embed_call", refused)
    with pytest.raises(sx.EmbedError):
        sx.embed(["a", "b", "c", "d"], M_QWEN)
    assert calls == [4]                       # Ollama being down is not made worse by retrying


def test_indexing_survives_a_machine_that_times_out_on_big_batches(env):
    def slow(texts, model):
        if len(texts) > 1:
            raise sx.EmbedError("ReadTimeout")
        return env["fake"]([texts[0]], model)

    (env["root"] / "src" / "many.py").write_text(
        "".join(f"def fn_{i}():\n    return {i}\n\n" for i in range(12)), encoding="utf-8")
    env["mp"].setattr(sx, "_embed_call", slow)
    assert sx.run_index(env["repo"]) is True
    assert _count("SELECT count(*) FROM chunks WHERE path='src/many.py'") == 12
    c = _db()
    try:
        assert store.meta_get(c, "state") == "ready"
    finally:
        c.close()


# --- write notifications: never dropped, never noisy -----------------------------

def test_a_start_while_a_worker_is_busy_is_remembered_not_dropped(env):
    import threading
    gate = threading.Event()
    busy = threading.Thread(target=gate.wait, daemon=True)
    busy.start()
    sx._threads["r1"] = busy
    try:
        assert env["real_start"](env["repo"]) is True
        assert "r1" in sx._dirty
        assert sx._threads["r1"] is busy          # no second worker
    finally:
        gate.set()
        busy.join()


def test_a_write_during_a_pass_gets_one_more_pass(env):
    import threading
    calls, running, release = [], threading.Event(), threading.Event()

    def run_index(repo, **k):
        calls.append(1)
        if len(calls) == 1:
            running.set()
            assert release.wait(10)
        return True

    env["mp"].setattr(sx, "run_index", run_index)
    assert env["real_start"](env["repo"]) is True
    assert running.wait(10)
    assert env["real_start"](env["repo"]) is True      # the write lands mid-pass
    release.set()
    worker = sx._threads["r1"]
    worker.join(timeout=20)
    assert not worker.is_alive()
    assert len(calls) == 2 and "r1" not in sx._dirty
    assert worker.sai_exiting is True


def test_a_start_that_lands_as_the_worker_exits_gets_a_fresh_worker(env):
    import threading
    gate = threading.Event()
    old = threading.Thread(target=gate.wait, daemon=True)
    old.start()
    old.sai_exiting = True
    sx._threads["r1"] = old
    try:
        assert env["real_start"](env["repo"]) is True
        new = sx._threads["r1"]
        assert new is not old and "r1" not in sx._dirty
        new.join(timeout=20)
        assert sx._state("r1") == "ready"
    finally:
        gate.set()
        old.join()


def test_a_stale_dirty_flag_does_not_cause_an_extra_pass(env):
    calls = []
    env["mp"].setattr(sx, "run_index", lambda repo, **k: calls.append(1) or True)
    sx._dirty.add("r1")
    assert env["real_start"](env["repo"]) is True
    sx._threads["r1"].join(timeout=20)
    assert len(calls) == 1 and "r1" not in sx._dirty


def test_notify_is_a_noop_when_the_feature_is_off(env):
    env["mp"].setattr(sx, "enabled", lambda: False)
    assert sx.notify_repo_files_changed(repo=env["repo"]) is False
    assert env["started"] == []


def test_notify_starts_indexing_for_a_repo_dict(env):
    assert sx.notify_repo_files_changed(repo=env["repo"]) is True
    assert env["started"] == ["r1"]


def test_notify_resolves_the_repo_from_the_session(env):
    row = {"id": "r1", "root_path": str(env["root"]), "name": "proj", "user_id": "user-a"}
    env["mp"].setattr("services.repositories.repository_for_session",
                      lambda sid: row if sid == "s1" else None)
    assert sx.notify_repo_files_changed(session_id="s1", user_id="user-a") is True
    assert env["started"] == ["r1"]
    assert sx.notify_repo_files_changed(session_id="s1", user_id="user-b") is False   # not theirs
    assert sx.notify_repo_files_changed(session_id="nope") is False
    assert sx.notify_repo_files_changed() is False
    assert env["started"] == ["r1"]


def test_notify_refuses_a_missing_folder_and_never_raises(env):
    assert sx.notify_repo_files_changed(repo={**env["repo"], "missing": True}) is False
    gone = {**env["repo"], "root_path": str(env["root"] / "gone")}
    assert sx.notify_repo_files_changed(repo=gone) is False
    assert env["started"] == []
    env["mp"].setattr(sx, "start_indexing", lambda r: (_ for _ in ()).throw(RuntimeError("x")))
    assert sx.notify_repo_files_changed(repo=env["repo"]) is False
