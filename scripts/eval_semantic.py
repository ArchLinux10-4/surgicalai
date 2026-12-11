#!/usr/bin/env python3
"""Evaluate semantic search on a real repo with a real Ollama embedding model.

Usage (Ollama running, models pulled). Two stages, so the decision does not cost a
long wait:

  1. SCREEN, about a minute per model. All the expected files plus a seeded sample of
     other files. A smaller corpus can only make retrieval easier, so a model that fails
     the screen would fail on the whole repo: stop there.
         python scripts/eval_semantic.py qwen3-embedding:0.6b nomic-embed-text --sample 150
  2. CONFIRM, the whole repo, for the screen's winner only. Run it in the background and
     keep working; vectors are reused from the screen where the text is identical.
         python scripts/eval_semantic.py qwen3-embedding:0.6b --cache-dir ~/.cache/sai-eval

Other options:
    --no-prefix       drop the document and query prefixes (a model with an empty document
                      prefix reuses its index, only the queries are re-embedded)
    --ref v1.2        measure another commit or tag instead of main
    --root /path      measure a folder as it is
    --cache-dir DIR   keep the index between runs

Why it does not index your working tree: the questions below, the code under test and
any new files you are working on would all be indexed, and they can outrank the real
answers (this happened on the first run: two of twelve questions had the feature's own
files in their top five). By default it checks out `--ref` (default `main`) into a
throwaway detached git worktree, so only committed files are measured. As a second
guard, any indexed file that contains a question verbatim (this script, once merged)
is left out, and the run prints what was left out.

It runs in a throwaway state directory, never ~/.surgicalai. Decision rules (written
before any numbers existed, see the plan): higher recall@5 wins, ties go to the
smaller download; best recall@5 below 8/12 means do not ship.
"""
import argparse
import dataclasses
import hashlib
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, ".."))
_STATE = None
repo_tools = sx = store = embed_model = None


def bootstrap(isolate=True, state_dir=None):
    """Import the backend. With isolate=True (the script) it first points the app at a
    throwaway state dir: DB_DIR is fixed when `database` is first imported, so the
    environment must be set before that, and ~/.surgicalai must never be touched.
    Tests pass isolate=False and patch database.DB_DIR themselves."""
    global _STATE, repo_tools, sx, store, embed_model
    if isolate:
        _STATE = state_dir or tempfile.mkdtemp(prefix="surgicalai-eval-")
        os.makedirs(_STATE, exist_ok=True)
        os.environ["SURGICALAI_STATE_DIR"] = _STATE
        os.environ["DATABASE_URL"] = ""
    sys.path.insert(0, os.path.join(REPO, "backend"))
    from services import repo_tools as _rt
    from services import semantic_index as _sx
    from services import semantic_store as _st
    from services.semantic_models import embed_model as _em
    repo_tools, sx, store, embed_model = _rt, _sx, _st, _em


# (question, files any of which counts as a hit). Paths confirmed with git ls-files.
QUESTIONS = [
    ("where do we handle a model that returns no text in ask mode",
     ["backend/services/pipeline/chat_stream.py", "backend/services/ask_plan_empty.py"]),
    ("which function copies a file from the open folder into the chat",
     ["backend/services/repo_apply.py"]),
    ("how does the Mac app download and install an update",
     ["desktop/src/updates.mjs", "desktop/src/macUpdateInstall.mjs"]),
    ("code that clicks and types in the browser for the agent",
     ["backend/services/browser_agent/actions.py", "backend/services/browser_agent/runner.py"]),
    ("where is the implementation plan JSON block parsed",
     ["backend/services/plan_artifact.py"]),
    ("long chat history gets summarized to save tokens",
     ["backend/routers/chat.py"]),
    ("detect the same tool call repeating in a loop",
     ["backend/services/grok_loop_guard.py"]),
    ("run SQL over an uploaded spreadsheet",
     ["backend/services/sheet_tools.py"]),
    ("how the Electron app starts the Python backend",
     ["desktop/src/server.mjs", "desktop/src/serverCore.mjs"]),
    ("what happens when GitHub code search returns nothing",
     ["backend/services/github_context_tools.py"]),
    ("open the bundled Ollama app when its server is down",
     ["backend/services/offline/bundled_ollama.py"]),
    ("stop a path from escaping the open folder",
     ["backend/services/repositories.py"]),
]


def leaks_question(text, questions=QUESTIONS):
    """True when a file's text contains any question verbatim (case-insensitive)."""
    low = text.lower()
    return any(q.lower() in low for q, _ in questions)


def install_leak_filter(excluded, questions=QUESTIONS):
    """Make the indexer skip files that contain a question verbatim. Records them in `excluded`."""
    real = repo_tools._all_files

    def filtered(root, prefix, *a, **k):
        paths, total = real(root, prefix, *a, **k)
        keep = []
        for rel in paths:
            try:
                with open(os.path.join(root, rel), encoding="utf-8", errors="ignore") as fh:
                    bad = leaks_question(fh.read(), questions)
            except OSError:
                bad = False
            if bad:
                if rel not in excluded:
                    excluded.append(rel)
            else:
                keep.append(rel)
        return keep, total - (len(paths) - len(keep))

    repo_tools._all_files = filtered
    return real


def repo_id(model_name, m, sample=None):
    """Index identity. Keyed by the document prefix, not by the --no-prefix flag: the query
    prefix does not change a stored vector, so a model whose document prefix is empty
    (qwen3) shares one index between the prefixed and unprefixed runs."""
    doc = hashlib.sha1(m.doc_prefix.encode()).hexdigest()[:6]
    return f"eval-{model_name.replace(':', '_')}-{doc}-{sample or 'all'}"


def install_sample_filter(always, n, seed=7):
    """Keep every file in `always` plus n seeded-random other indexable files."""
    real = repo_tools._all_files

    def filtered(root, prefix, *a, **k):
        paths, total = real(root, prefix, *a, **k)
        must = [p for p in paths if p in always]
        rest = sorted(p for p in paths if p not in always and sx._indexable(p))
        random.Random(seed).shuffle(rest)
        keep = sorted(must + rest[:n])
        return keep, total - (len(paths) - len(keep))

    repo_tools._all_files = filtered


def run(model_name, root, no_prefix=False, questions=QUESTIONS, sample=None, seed=7):
    m = embed_model(model_name)
    if m is None:
        raise SystemExit(f"unknown model {model_name}")
    if no_prefix:
        m = dataclasses.replace(m, doc_prefix="", query_prefix="")
    sx.enabled = lambda: True      # run_index returns at once when this is false
    sx.model_id = lambda: m
    excluded = []
    original = repo_tools._all_files
    install_leak_filter(excluded, questions)
    if sample:
        install_sample_filter({p for _, exp in questions for p in exp}, sample, seed)
    real_call, counted = sx._embed_call, {"n": 0}

    def counting(texts, model):
        counted["n"] += len(texts)
        return real_call(texts, model)

    sx._embed_call = counting
    try:
        repo = {"id": repo_id(model_name, m, sample), "root_path": root}
        t0 = time.monotonic()
        while not sx.run_index(repo):
            conn = store.connect(repo["id"])
            failed = store.meta_get(conn, "state") == "error"
            why = store.meta_get(conn, "error")
            conn.close()
            if failed:
                raise SystemExit(f"embedding failed: {why} (is Ollama running and the model pulled?)")
            # With no time budget, run_index returns False only for an error, a cancel or
            # a disabled setting. Looping again would spin forever, so stop and say so.
            raise SystemExit("indexing stopped without finishing and without an error; not retrying")
        secs = time.monotonic() - t0
        fresh = counted["n"]
    finally:
        repo_tools._all_files = original
        sx._embed_call = real_call
    conn = store.connect(repo["id"])
    mat, rows = store.load(repo["id"], conn)
    files = conn.execute("SELECT count(*) FROM files").fetchone()[0]
    conn.close()
    hits5 = hits10 = 0
    detail = []
    for question, expected in questions:
        q = sx.embed([question], m, query=True)[0]
        paths = []
        for i, _score in store.top_k(mat, q, 60):
            if rows[i][0] not in paths:
                paths.append(rows[i][0])
        r5 = any(p in expected for p in paths[:5])
        r10 = any(p in expected for p in paths[:10])
        hits5 += r5
        hits10 += r10
        rank = next((n + 1 for n, p in enumerate(paths) if p in expected), None)
        detail.append((question, r5, rank, paths[:5]))
    indexed = {r[0] for r in rows}
    missing = sorted({p for _, exp in questions for p in exp} - indexed)
    return {"model": model_name, "no_prefix": no_prefix, "files": files, "chunks": len(rows),
            "seconds": secs, "embedded": fresh, "sample": sample, "hits5": hits5, "hits10": hits10, "n": len(questions),
            "detail": detail, "excluded": excluded, "expected_not_indexed": missing}


def _sh(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def machine_info():
    """The machine the numbers came from. Indexing speed depends on it; recall does not."""
    chip = _sh(["sysctl", "-n", "machdep.cpu.brand_string"]) or "unknown chip"
    mem = _sh(["sysctl", "-n", "hw.memsize"])
    ram = f"{int(mem) / 2**30:.0f} GB" if mem.isdigit() else "unknown RAM"
    return f"{chip}, {ram}"


def ollama_ps():
    """Resident size, GPU share and context of the loaded models (read right after indexing)."""
    return _sh(["ollama", "ps"]) or "ollama ps unavailable"


def _worktree(ref):
    path = tempfile.mkdtemp(prefix="surgicalai-eval-tree-")
    os.rmdir(path)   # git wants to create it
    subprocess.run(["git", "-C", REPO, "worktree", "add", "--detach", path, ref],
                   check=True, capture_output=True, text=True)
    sha = subprocess.run(["git", "-C", path, "rev-parse", "--short", "HEAD"],
                         check=True, capture_output=True, text=True).stdout.strip()
    return path, sha


def _drop_worktree(path):
    subprocess.run(["git", "-C", REPO, "worktree", "remove", "--force", path],
                   capture_output=True, text=True)
    shutil.rmtree(path, ignore_errors=True)


SCREEN_FILES = 150     # default size of the sample in a screen


def verdict(hits5, n, screen):
    """The pre-written decision rule. A screen can only rule a model out, never in."""
    if hits5 < 8 * n / 12:
        return "FAIL: recall@5 is below 8 of 12. Do not ship." if not screen else \
            "SCREEN FAIL: below 8 of 12 even on the easier corpus. Stop; the full repo cannot do better."
    return "SCREEN PASS: confirm on the whole repo before deciding." if screen else "PASS: meets the 8 of 12 bar."


def report(res, label, machine):
    cps = res["embedded"] / res["seconds"] if res["seconds"] and res["embedded"] else 0
    corpus = f"sample of {res['sample']} files + the expected files (SCREEN)" if res["sample"] else "whole repo"
    print(f"\nmodel={res['model']} prefixes={'off' if res['no_prefix'] else 'on'} source={label}")
    print(f"corpus: {corpus}; files={res['files']} chunks={res['chunks']}")
    reuse = "" if res["embedded"] else " (all vectors reused, nothing embedded)"
    print(f"indexing: {res['seconds']:.1f}s, embedded {res['embedded']} chunks"
          f"{f', {cps:.1f} chunks/s' if cps else ''}{reuse}")
    print(f"left out because they contain a question verbatim: {res['excluded'] or 'none'}")
    if res["expected_not_indexed"]:
        print(f"WARNING expected files that were not indexed (results are not valid): {res['expected_not_indexed']}")
    print(f"recall@5={res['hits5']}/{res['n']} recall@10={res['hits10']}/{res['n']}   "
          f"{verdict(res['hits5'], res['n'], bool(res['sample']))}")
    for question, hit5, rank, top in res["detail"]:
        print(f"  {'HIT ' if hit5 else 'miss'} rank={rank if rank else '>60':>4}  {question}")
        if not hit5:
            print(f"        top5: {top}")


def main():
    ap = argparse.ArgumentParser(description="Evaluate semantic search (see the file docstring).")
    ap.add_argument("models", nargs="+", help="one or more embedding model ids")
    ap.add_argument("--sample", type=int, nargs="?", const=SCREEN_FILES, default=None,
                    help=f"SCREEN: expected files + N other files (default {SCREEN_FILES} when given bare)")
    ap.add_argument("--ref", default="main", help="commit/branch/tag to measure (default main)")
    ap.add_argument("--root", help="measure this folder as-is instead of a git ref")
    ap.add_argument("--no-prefix", action="store_true", help="also run without prefixes (A/B)")
    ap.add_argument("--cache-dir", help="keep the index here so later runs reuse vectors")
    args = ap.parse_args()
    state = os.path.expanduser(args.cache_dir) if args.cache_dir else None
    bootstrap(isolate=True, state_dir=state)
    tree = None
    results = []
    try:
        if args.root:
            root, label = os.path.abspath(args.root), f"folder {args.root}"
        else:
            tree, sha = _worktree(args.ref)
            root, label = tree, f"{args.ref} @ {sha} (clean worktree)"
        machine = machine_info()
        print(f"machine: {machine}")
        for name in args.models:
            for no_prefix in ([False, True] if args.no_prefix else [False]):
                res = run(name, root, no_prefix, sample=args.sample)
                results.append(res)
                report(res, label, machine)
        print("\nollama ps after indexing:\n  " + ollama_ps().replace("\n", "\n  "))
    finally:
        if tree:
            _drop_worktree(tree)
        if _STATE and not state:
            shutil.rmtree(_STATE, ignore_errors=True)
    if len(results) > 1:
        print("\nsummary (higher recall@5 wins; a tie goes to the smaller download)")
        for r in results:
            print(f"  {r['model']:24s} prefixes={'off' if r['no_prefix'] else 'on '} "
                  f"recall@5={r['hits5']}/{r['n']} recall@10={r['hits10']}/{r['n']} "
                  f"{'screen' if r['sample'] else 'full'}")


if __name__ == "__main__":
    main()
