"""The evaluation script decides whether Phase 2 ships, so its own logic is tested.

A wrong recall number here would be a false go or a false stop. These tests use a
deterministic fake embedder and tiny trees where the right answer is known by hand.
"""
import re
import sys
import zlib
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "scripts"))

import database
import eval_semantic as ev

ev.bootstrap(isolate=False)       # no environment changes inside the test process

from services import semantic_index as sx
from services import semantic_store as store


def _fake(texts, model):
    out = []
    for t in texts:
        v = np.zeros(64, dtype=np.float32)
        for w in re.findall(r"[a-z]+", t.lower()):
            v[zlib.crc32(w.encode()) % 64] += 1.0
        out.append(v.tolist())
    return out


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_DIR", tmp_path / "state")      # never ~/.surgicalai
    store._cache.clear()
    monkeypatch.setattr(sx, "_embed_call", _fake)
    monkeypatch.setattr(sx, "enabled", lambda: True)                  # run() overwrites these;
    monkeypatch.setattr(sx, "model_id", lambda: None)                 # monkeypatch restores them
    monkeypatch.setattr(sx, "ensure_started", lambda *a, **k: True)
    root = tmp_path / "tree"
    root.mkdir()

    def add(rel, body):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    return root, add


def _fn(name, words):
    return f"def {name}():\n    # {words}\n    return 1\n"


def test_leaks_question_is_case_insensitive_and_exact_phrase_only():
    qs = [("where is the parser", ["a.py"])]
    assert ev.leaks_question("# Where Is The Parser?\n", qs)
    assert not ev.leaks_question("where the parser is", qs)
    assert ev.leaks_question("x", ev.QUESTIONS) is False
    assert ev.leaks_question(ev.QUESTIONS[0][0], ev.QUESTIONS)


def test_recall_numbers_match_a_hand_computed_ranking(setup):
    root, add = setup
    # Q-A: its answer is the only file that talks about zebras: rank 1.
    add("answer_a.py", _fn("zebra_quartz", "zebra quartz"))
    # Q-B: eight decoys talk about mangos far more than the expected file does.
    add("answer_b.py", _fn("cherry_only", "cherry"))
    for i in range(8):
        add(f"decoy{i}.py", _fn(f"mango_papaya_{i}", "mango papaya"))
    # Asked in reverse word order: the fake embedder ignores order, and no file contains
    # the question verbatim (a file that did would, correctly, be left out).
    qs = [("quartz zebra", ["answer_a.py"]),
          ("papaya mango", ["answer_b.py"])]
    res = ev.run("nomic-embed-text", str(root), questions=qs)
    (qa, hit_a, rank_a, _), (qb, hit_b, rank_b, top_b) = res["detail"]
    assert (hit_a, rank_a) == (True, 1)
    # Ten files: eight decoys outrank answer_b, so it is 9th or 10th. That misses @5 and,
    # because 10 <= 10, still counts at @10.
    assert hit_b is False and rank_b in (9, 10)
    assert res["hits5"] == 1 and res["hits10"] == 2 and res["n"] == 2
    assert "answer_b.py" not in top_b
    assert res["files"] == 10 and res["chunks"] == 10


def test_recall_at_10_counts_a_rank_between_6_and_10(setup):
    root, add = setup
    add("target.py", _fn("kiwi_target", "melon"))
    for i in range(6):
        add(f"decoy{i}.py", _fn(f"melon_{i}", "melon melon melon melon"))
    res = ev.run("nomic-embed-text", str(root), questions=[("melon fruit", ["target.py"])])
    _q, hit5, rank, _top = res["detail"][0]
    assert 5 < rank <= 10
    assert hit5 is False and res["hits5"] == 0 and res["hits10"] == 1


def test_a_file_that_contains_the_question_is_left_out_reported_and_not_indexed(setup):
    root, add = setup
    add("answer.py", _fn("zebra_quartz", "zebra quartz"))
    q = "quartz zebra quartz zebra quartz zebra"
    add("eval_notes.py", f'# QUESTION: "{q}"\n' + _fn("zebra_quartz_note", "zebra quartz"))
    qs = [(q, ["answer.py"])]
    res = ev.run("nomic-embed-text", str(root), questions=qs)
    assert res["excluded"] == ["eval_notes.py"]
    conn = store.connect(ev.repo_id("nomic-embed-text", ev.embed_model("nomic-embed-text")))
    try:
        indexed = {r[0] for r in conn.execute("SELECT path FROM files")}
        paths = {r[0] for r in conn.execute("SELECT path FROM chunks")}
    finally:
        conn.close()
    assert indexed == {"answer.py"} and "eval_notes.py" not in paths
    assert res["detail"][0][2] == 1


def test_without_the_filter_a_self_referencing_file_would_steal_rank_one(setup, monkeypatch):
    """Proves the filter is what protects the result, not luck in the fixture."""
    root, add = setup
    add("answer.py", _fn("zebra_quartz", "zebra"))
    q = "quartz zebra quartz zebra quartz zebra"
    add("eval_notes.py", _fn("zebra_quartz_zebra_quartz", "zebra quartz zebra quartz zebra quartz") + f"# {q}\n")
    monkeypatch.setattr(ev, "install_leak_filter", lambda excluded, qs=None: ev.repo_tools._all_files)
    res = ev.run("nomic-embed-text", str(root), questions=[(q, ["answer.py"])])
    assert res["detail"][0][2] != 1          # the polluted run puts the answer below rank 1
    assert res["excluded"] == []


def test_the_filter_never_leaks_past_the_run_and_restores_the_real_lister(setup):
    root, add = setup
    add("a.py", _fn("f", "alpha"))
    before = ev.repo_tools._all_files
    ev.run("nomic-embed-text", str(root), questions=[("alpha marks", ["a.py"])])
    assert ev.repo_tools._all_files is before

    def boom(texts, model):
        raise sx.EmbedError("ConnectError")
    sx._embed_call = boom
    try:
        with pytest.raises(SystemExit) as exc:
            ev.run("nomic-embed-text", str(root), no_prefix=True, questions=[("alpha marks", ["a.py"])])
        assert "ConnectError" in str(exc.value)
    finally:
        sx._embed_call = _fake
    assert ev.repo_tools._all_files is before          # restored even on failure


def test_filter_keeps_the_file_list_complete_so_deletions_logic_is_unchanged(setup):
    root, add = setup
    add("keep.py", _fn("f", "alpha"))
    add("q.py", "# the leaked question\n" + _fn("g", "y"))
    excluded = []
    real = ev.install_leak_filter(excluded, [("the leaked question", ["keep.py"])])
    try:
        paths, total = ev.repo_tools._all_files(str(root), "")
    finally:
        ev.repo_tools._all_files = real
    assert paths == ["keep.py"] and total == 1 and excluded == ["q.py"]


def test_an_expected_file_that_is_not_indexed_is_flagged_not_silently_counted_as_a_miss(setup):
    root, add = setup
    add("a.py", _fn("f", "alpha"))
    res = ev.run("nomic-embed-text", str(root), questions=[("alpha marks", ["a.py", "gone/deleted.py"])])
    assert res["expected_not_indexed"] == ["gone/deleted.py"]
    res2 = ev.run("nomic-embed-text", str(root), questions=[("alpha marks", ["a.py"])])
    assert res2["expected_not_indexed"] == []


def test_no_prefix_flag_removes_both_prefixes(setup):
    root, add = setup
    add("a.py", _fn("f", "alpha"))
    seen = []
    sx._embed_call = lambda texts, model: seen.append((model.doc_prefix, model.query_prefix)) or _fake(texts, model)
    try:
        ev.run("nomic-embed-text", str(root), no_prefix=True, questions=[("alpha marks", ["a.py"])])
        assert seen and set(seen) == {("", "")}
        seen.clear()
        ev.run("nomic-embed-text", str(root), no_prefix=False, questions=[("alpha marks", ["a.py"])])
        assert ("search_document: ", "search_query: ") in set(seen)
    finally:
        sx._embed_call = _fake


def test_machine_info_never_raises_when_the_tools_are_missing(monkeypatch):
    def nope(*a, **k):
        raise FileNotFoundError("no sysctl")
    monkeypatch.setattr(ev.subprocess, "run", nope)
    assert ev.machine_info() == "unknown chip, unknown RAM"
    assert ev.ollama_ps() == "ollama ps unavailable"


def test_machine_info_reports_the_chip_and_memory(monkeypatch):
    class R:
        returncode = 0

        def __init__(self, out):
            self.stdout = out

    def fake(cmd, **k):
        return R("Apple M1 Max\n" if "brand_string" in cmd[-1] else str(16 * 2**30))
    monkeypatch.setattr(ev.subprocess, "run", fake)
    assert ev.machine_info() == "Apple M1 Max, 16 GB"


# --- the faster two-stage design: screen on a sample, reuse vectors, decide by the rule ---

def test_the_sample_keeps_every_expected_file_and_only_n_others_deterministically(setup):
    root, add = setup
    add("want.py", _fn("wanted", "alpha"))
    for i in range(30):
        add(f"other{i}.py", _fn(f"o{i}", "beta"))
    qs = [("alpha marks", ["want.py"])]
    a = ev.run("nomic-embed-text", str(root), questions=qs, sample=5)
    assert a["files"] == 6 and a["chunks"] == 6          # want.py + 5 others
    conn = store.connect(ev.repo_id("nomic-embed-text", ev.embed_model("nomic-embed-text"), 5))
    first = {r[0] for r in conn.execute("SELECT path FROM files")}
    conn.close()
    assert "want.py" in first and len(first) == 6
    # same seed, same sample; a different seed picks different distractors
    b = ev.run("nomic-embed-text", str(root), questions=qs, sample=5, seed=7)
    assert b["embedded"] == 0
    c = ev.run("nomic-embed-text", str(root), questions=qs, sample=5, seed=99)
    conn = store.connect(ev.repo_id("nomic-embed-text", ev.embed_model("nomic-embed-text"), 5))
    second = {r[0] for r in conn.execute("SELECT path FROM files")}
    conn.close()
    assert "want.py" in second and len(second) == 6
    assert second != first                                 # a new seed picks new distractors
    assert c["embedded"] > 0


def test_an_unsampled_run_sees_the_whole_tree_and_is_a_different_index(setup):
    root, add = setup
    add("want.py", _fn("wanted", "alpha"))
    for i in range(12):
        add(f"other{i}.py", _fn(f"o{i}", "beta"))
    qs = [("alpha marks", ["want.py"])]
    part = ev.run("nomic-embed-text", str(root), questions=qs, sample=3)
    full = ev.run("nomic-embed-text", str(root), questions=qs)
    assert part["files"] == 4 and full["files"] == 13
    assert ev.repo_id("m", ev.embed_model("nomic-embed-text"), 3) != ev.repo_id("m", ev.embed_model("nomic-embed-text"))


def test_embedded_counts_only_chunks_actually_sent_and_a_rerun_sends_none(setup):
    root, add = setup
    for i in range(5):
        add(f"f{i}.py", _fn(f"fn{i}", "alpha"))
    qs = [("alpha marks", ["f0.py"])]
    first = ev.run("nomic-embed-text", str(root), questions=qs)
    assert first["embedded"] == 5
    again = ev.run("nomic-embed-text", str(root), questions=qs)
    assert again["embedded"] == 0                          # the index is reused, nothing re-sent
    assert again["hits5"] == first["hits5"]


def test_a_model_with_an_empty_document_prefix_reuses_its_index_for_the_no_prefix_run(setup):
    root, add = setup
    for i in range(4):
        add(f"f{i}.py", _fn(f"fn{i}", "alpha"))
    qs = [("alpha marks", ["f0.py"])]
    q = ev.embed_model("qwen3-embedding:0.6b")
    assert q.doc_prefix == ""                              # the premise of the reuse
    with_prefix = ev.run("qwen3-embedding:0.6b", str(root), questions=qs)
    without = ev.run("qwen3-embedding:0.6b", str(root), no_prefix=True, questions=qs)
    assert with_prefix["embedded"] == 4 and without["embedded"] == 0
    # nomic does have a document prefix, so removing it must NOT reuse the prefixed index
    n = ev.embed_model("nomic-embed-text")
    assert n.doc_prefix != ""
    assert ev.repo_id("nomic-embed-text", n) != ev.repo_id("nomic-embed-text", ev.dataclasses.replace(n, doc_prefix=""))
    p1 = ev.run("nomic-embed-text", str(root), questions=qs)
    p2 = ev.run("nomic-embed-text", str(root), no_prefix=True, questions=qs)
    assert p1["embedded"] == 4 and p2["embedded"] == 4


def test_the_embed_counter_is_removed_after_the_run(setup):
    root, add = setup
    add("a.py", _fn("f", "alpha"))
    before = sx._embed_call
    ev.run("nomic-embed-text", str(root), questions=[("alpha marks", ["a.py"])])
    assert sx._embed_call is before


def test_the_decision_rule_is_exactly_8_of_12_and_a_screen_can_only_rule_out():
    assert "FAIL" in ev.verdict(7, 12, screen=False) and "Do not ship" in ev.verdict(7, 12, screen=False)
    assert ev.verdict(8, 12, screen=False).startswith("PASS")
    assert ev.verdict(12, 12, screen=False).startswith("PASS")
    assert ev.verdict(7, 12, screen=True).startswith("SCREEN FAIL")
    assert ev.verdict(8, 12, screen=True).startswith("SCREEN PASS") and "confirm" in ev.verdict(8, 12, screen=True)
    assert "PASS: meets" not in ev.verdict(11, 12, screen=True)       # a screen never says "ship"


def test_an_index_run_that_stops_without_an_error_ends_the_eval_instead_of_spinning(setup, monkeypatch):
    root, add = setup
    add("a.py", _fn("f", "alpha"))
    calls = []
    monkeypatch.setattr(sx, "run_index", lambda repo, **k: calls.append(1) or False)
    with pytest.raises(SystemExit) as exc:
        ev.run("nomic-embed-text", str(root), questions=[("alpha marks", ["a.py"])])
    assert "without finishing" in str(exc.value)
    assert len(calls) == 1                       # one attempt, not a loop
    assert ev.repo_tools._all_files.__name__ != "filtered"      # filters were removed again
