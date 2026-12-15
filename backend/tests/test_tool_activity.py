"""Tool activity events: labels, redaction, tracker, trail, and the Grok loop.

Each test guards a failure a browser check would not reliably catch.
Run from backend/: pytest tests/test_tool_activity.py
"""
import asyncio
import json

from services.tool_activity import (
    ToolTracker,
    ToolTrail,
    describe_request,
    note_at,
    summarize_result,
)
from services import grok_ask_plan_native as gapn


def test_describe_request_accepts_json_string_and_dict_and_rejects_invalid():
    body = {"terms": ["handle_login", "session"], "reason": "need it"}
    from_dict = describe_request("search", body)
    from_json = describe_request("search", json.dumps(body))
    assert from_dict["label"] == from_json["label"] == "Searching the code"
    assert from_dict["target"] == from_json["target"] == "handle_login, session"
    assert describe_request("search", {"_invalid": "not json"}) is None


def test_redact_strips_bearer_sk_and_aws_keys_from_targets():
    git = describe_request("git", "git -c http.extraheader=Bearer supersecret123 push")
    assert "supersecret123" not in git["target"]
    assert "[redacted]" in git["target"]

    aws = describe_request(
        "aws",
        "aws s3 cp --token sk-abcdefghijklmnopqrstuvwxyz s3://bucket",
    )
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in aws["target"]
    assert "[redacted]" in aws["target"]

    key = describe_request("git", "git push https://AKIAIOSFODNN7EXAMPLE@github.com/x")
    assert "AKIAIOSFODNN7EXAMPLE" not in key["target"]
    assert "[redacted]" in key["target"]


def test_summarize_file_never_includes_body_and_marks_missing_failed():
    body = "super-secret-body-xyz"
    note = f"FILE: a.py (2 lines)\n```\ndef secret():\n    return '{body}'\n```"
    ok, summary, preview = summarize_result("file", note)
    assert ok is True
    assert body not in summary
    assert body not in preview
    assert "a.py (2 lines)" in preview

    ok, summary, _preview = summarize_result("file", "FILE NOT FOUND: 'missing.py'")
    assert ok is False
    assert "FILE NOT FOUND" in summary


def test_tracker_approval_then_running_and_close_all():
    tracker = ToolTracker(agent="grok", id_prefix="")
    start = tracker.start("git", "git status")
    waiting = tracker.observe({"type": "git_approval_needed", "command": "git status"})
    running = tracker.observe({"type": "git_cli", "exit_code": 0, "stdout": "clean"})
    assert waiting["id"] == start["id"]
    assert waiting["status"] == "waiting"
    assert running["id"] == start["id"]
    assert running["status"] == "running"

    tracker.start("search", {"terms": ["left open"]})
    closed = tracker.close_all()
    assert len(closed) == 2
    assert all(ev["status"] == "stopped" and ev["summary"] == "Stopped" for ev in closed)
    assert tracker.end("should be a no-op") is None


def test_local_activity_waits_then_runs():
    tracker = ToolTracker(agent="claude", id_prefix="")
    start = tracker.start("local", "action: exec\nnpm test")
    assert start["label"] == "Running a local command"
    assert "npm test" in start["target"]
    waiting = tracker.observe({"type": "local_approval_needed", "command": "npm test"})
    running = tracker.observe({"type": "local_cli", "exit_code": 0, "stdout": "ok"})
    assert waiting["status"] == "waiting"
    assert running["status"] == "running"
    assert waiting["id"] == start["id"] == running["id"]


def test_trail_merges_caps_and_stops_open_rows():
    trail = ToolTrail()
    trail.observe({"type": "tool_activity", "id": "t1", "phase": "start", "kind": "search", "label": "Searching the code"})
    trail.observe({"type": "tool_activity", "id": "t1", "phase": "end", "ok": True, "ms": 12, "summary": "3 hits"})
    trail.observe({"type": "tool_activity", "id": "t1", "phase": "start", "label": "duplicate"})
    assert trail.rows()[0]["summary"] == "3 hits"
    assert trail.rows()[0]["status"] == "done"

    for i in range(45):
        trail.observe({"type": "tool_activity", "id": f"x{i}", "phase": "start", "kind": "file", "label": "Reading files"})
    rows = trail.rows()
    assert len(rows) == 40
    assert rows[5]["id"] == "more"
    assert "more steps" in rows[5]["label"]
    # The unfinished x* rows are stopped at save time, not left running.
    assert rows[-1]["status"] == "stopped"


def test_note_at_ignores_a_steering_message_appended_after_the_pair():
    messages = [
        {"role": "assistant", "content": "I'll look."},
        {"role": "user", "content": "FILE: a.py (4 lines)"},
        {"role": "user", "content": "Also, steer: change the color."},
    ]
    assert note_at(messages, 0) == "FILE: a.py (4 lines)"
    assert note_at(messages, 5) == ""


# ── Grok Ask/Plan loop emits matched start/end without dropping progress ──

class _Fn:
    def __init__(self, name=None, arguments=None):
        self.name = name
        self.arguments = arguments


class _TCDelta:
    def __init__(self, index, id=None, name=None, arguments=None):
        self.index = index
        self.id = id
        self.function = _Fn(name, arguments)


class _Delta:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls


class _Choice:
    def __init__(self, delta=None, finish_reason=None):
        self.delta = delta
        self.finish_reason = finish_reason


class _Chunk:
    def __init__(self, delta=None, finish_reason=None):
        self.choices = [_Choice(delta, finish_reason)]


def _iter_chunks(stream, **_kw):
    return iter(stream)


def _drain(agen):
    async def _run():
        return [x async for x in agen]
    return asyncio.run(_run())


def _events(chunks):
    return [json.loads(c[6:]) for c in chunks]


def _run(rounds, execute):
    call_log = []

    def _chat(client, model=None, messages=None, temperature=None, tools=None, stream=None, **_extra):
        call_log.append(1)
        return rounds[len(call_log) - 1]

    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(),
        chat_model="grok-4.5",
        all_messages=[
            {"role": "system", "content": "You are SurgicalAI."},
            {"role": "user", "content": "How does login work?"},
        ],
        mode="ask",
        gh_nat_enabled=False,
        gh_known_repos=[],
        symbol_maps_by_name={},
        file_content_lookup={},
        execute_tool_round_fn=execute,
        chat_create_fn=_chat,
        iter_chunks_fn=_iter_chunks,
        max_rounds=4,
        deadline_s=30,
        session_id="s", user_id="u", dlog=lambda *a, **k: None,
    )
    return _events(_drain(agen))


def test_grok_loop_emits_matched_tool_activity_and_keeps_progress():
    args = json.dumps({"terms": ["handle_login"], "reason": "need it"})
    rounds = [
        [
            _Chunk(_Delta(tool_calls=[_TCDelta(0, id="call_1", name="request_search", arguments=args)])),
            _Chunk(finish_reason="tool_calls"),
        ],
        [
            _Chunk(_Delta(content="handle_login returns 200.")),
            _Chunk(finish_reason="stop"),
        ],
    ]

    def _execute(*, sr_match, fr_match, gr_match, **_kw):
        assert sr_match is not None
        return ["FILE search hit: def handle_login"]

    events = _run(rounds, _execute)
    activity = [e for e in events if e["type"] == "tool_activity"]
    starts = [e for e in activity if e["phase"] == "start"]
    ends = [e for e in activity if e["phase"] == "end"]
    assert len(starts) == 1 and len(ends) == 1
    assert starts[0]["id"] == ends[0]["id"]
    assert starts[0]["kind"] == "search"
    assert "handle_login" in starts[0]["target"]
    assert any(e["type"] == "progress" for e in events)
    tokens = [e for e in events if e["type"] == "token"]
    assert tokens and events.index(ends[0]) < events.index(tokens[-1])


def test_grok_blocked_round_leaves_no_open_tool_row():
    args = json.dumps({"reason": "The file is not in this chat."})
    rounds = [[
        _Chunk(_Delta(tool_calls=[_TCDelta(0, id="call_b", name="report_blocked", arguments=args)])),
        _Chunk(finish_reason="tool_calls"),
    ]]
    events = _run(rounds, lambda **_kw: ["unused"])
    activity = [e for e in events if e["type"] == "tool_activity"]
    started = {e["id"] for e in activity if e["phase"] == "start"}
    ended = {e["id"] for e in activity if e["phase"] == "end"}
    assert started == ended


# --- repo tool rows: find_symbol, outline, semantic_search, honest failures ---------

def test_repo_rows_name_find_symbol_outline_and_semantic_search():
    sem = describe_request("repo", {"tool": "semantic_search", "query": "retry failed payments"})
    assert sem["label"] == "Searching by meaning" and sem["done_label"] == "Searched by meaning"
    assert sem["target"] == "retry failed payments" and sem["tool"] == "semantic_search"

    sym = describe_request("repo", {"tool": "find_symbol", "pattern": "PlanCard"})
    assert sym["label"] == "Finding a definition" and sym["target"] == "PlanCard"

    out = describe_request("repo", {"tool": "outline", "path": "a.py"})
    assert out["label"] == "Outlining a file" and out["target"] == "a.py"

    lint = describe_request("repo", {"tool": "read_lints", "paths": ["src/a.py", "src/b.js"]})
    assert lint["label"] == "Checking for errors" and lint["done_label"] == "Checked for errors"
    assert lint["target"] == "src/a.py, src/b.js" and lint["tool"] == "read_lints"


def test_repo_target_falls_back_from_query_to_terms_regex_pattern_then_path():
    assert describe_request("repo", {"tool": "search_repo", "regex": r"def \w+_handler"})["target"] == r"def \w+_handler"
    assert describe_request("repo", {"tool": "search_repo", "terms": ["alpha", "beta"]})["target"] == "alpha, beta"
    assert describe_request("repo", {"tool": "find_files", "pattern": "**/*.tsx"})["target"] == "**/*.tsx"
    assert describe_request("repo", {"tool": "read_repo_file", "path": "src/x.py"})["target"] == "src/x.py"
    assert describe_request("repo", {"tool": "read_lints", "paths": ["a.py"]})["target"] == "a.py"
    # terms still win over a path, as before
    assert describe_request("repo", {"tool": "search_repo", "terms": ["t"], "path": "src"})["target"] == "t"


def test_repo_payload_as_a_json_string_describes_the_same():
    body = {"tool": "semantic_search", "query": "where do we retry"}
    assert describe_request("repo", json.dumps(body)) == describe_request("repo", body)


def test_repo_targets_are_redacted_like_every_other_target():
    row = describe_request("repo", {"tool": "semantic_search", "query": "token sk-abcdefghijklmnopqrstuvwxyz here"})
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in row["target"]


def test_repo_failure_replies_show_as_failed_but_results_and_building_do_not():
    for text in (
        "Repo tool failed: boom",
        "That path is outside the open folder.",
        "Semantic search is turned off. The user can turn it on in Settings, Models. Use search_repo",
        "Semantic search needs the local Ollama app, which is not running. Use search_repo meanwhile.",
        "Semantic search could not reach the embedding model right now. Use search_repo.",
        "Semantic search failed (RuntimeError). Use search_repo meanwhile.",
        "The embedding model qwen3-embedding:0.6b is not downloaded yet. The user can download it",
        "read_lints needs paths (up to 10 files).",
    ):
        ok, summary, preview = summarize_result("repo", text)
        assert ok is False, text
        assert summary and preview == ""
    hit = "src/payments/retry.py:1-3  function retry_failed_payments  (0.52)\n    def retry_failed_payments(order):"
    ok, summary, preview = summarize_result("repo", hit)
    assert ok is True and summary.startswith("src/payments/retry.py:1-3")
    building = "The semantic index is still being built for this folder, nothing is searchable yet. Files indexed so far: 4 of 90."
    ok, summary, _ = summarize_result("repo", building)
    assert ok is True and summary.startswith("The semantic index is still being built")


def test_the_failure_prefixes_apply_to_repo_rows_only():
    # A file body that happens to start the same way is not a failed repo call elsewhere.
    ok, _s, _p = summarize_result("search", "Repo tool failed: not a repo row")
    assert ok is True


def test_tracker_start_and_end_for_a_semantic_search_call():
    tracker = ToolTracker(agent="claude", id_prefix="")
    start = tracker.start("repo", {"tool": "semantic_search", "query": "retry failed payments"})
    assert start["label"] == "Searching by meaning" and start["target"] == "retry failed payments"
    end = tracker.end("src/payments/retry.py:1-3  function retry_failed_payments  (0.52)\n    def retry...")
    assert end["id"] == start["id"] and end["ok"] is True
    assert end["summary"].startswith("src/payments/retry.py:1-3")
    assert end["phase"] == "end" and end["preview"].startswith("src/payments/retry.py:1-3")
    # The done label travels on the start event; the frontend uses it when the row finishes.
    assert start["done_label"] == "Searched by meaning"

    failed = ToolTracker(agent="claude", id_prefix="")
    failed.start("repo", {"tool": "semantic_search", "query": "x"})
    row = failed.end("Semantic search is turned off. The user can turn it on in Settings, Models.")
    assert row["ok"] is False


# ── plans lookups carry the plans they found ────────────────────────────────

_P1 = "11111111-2222-4333-8444-555555555555"
_P2 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
_PLANS_NOTE = (
    f'- [Billing retries](#plan/{_P1}) · chat "Billing" · updated 2026-12-01 · 1/3 steps done\n'
    f"- [Other](#plan/{_P2}) · chat deleted · updated 2026-12-02 · 0/0 steps done\nContinue."
)


class _M:
    def __init__(self, body):
        self._b = body

    def group(self, _n):
        return self._b


def test_plans_rows_are_described_not_called_working():
    from services.tool_activity import describe_request
    d = describe_request("plans", '{"action":"search","query":"billing"}')
    assert (d["kind"], d["label"], d["target"]) == ("plans", "Searching your plans", "billing")
    assert describe_request("plans", {"action": "read", "plan_id": _P1})["label"] == "Opening a plan"
    assert describe_request("plans", "not json")["label"] == "Searching your plans"


def test_plans_end_event_carries_hits_and_summary():
    from services.tool_activity import ToolTracker
    t = ToolTracker(id_prefix="x")
    start = t.start("plans", {"action": "search", "query": "billing"})
    end = t.end(_PLANS_NOTE)
    assert start["kind"] == "plans"
    assert [h["id"] for h in end["plans"]] == [_P1, _P2]
    assert end["summary"] == "Found 2 plans"
    assert end["ok"] is True


def test_plans_no_match_and_failure_carry_no_hits():
    from services.tool_activity import ToolTracker
    t = ToolTracker(id_prefix="x")
    t.start("plans", {"action": "search", "query": "zzz"})
    end = t.end("No plans matched.\nContinue.")
    assert "plans" not in end and end["summary"] == "No plans matched."
    t.start("plans", {"action": "search"})
    end = t.end(_PLANS_NOTE, ok=False)
    assert "plans" not in end


def test_begin_tags_starts_a_plans_row_and_finish_ends_it():
    from services.tool_activity import ToolTracker
    t = ToolTracker(id_prefix="x")
    events = t.begin_tags(pl=_M('{"action":"list"}'))
    assert [e["kind"] for e in events] == ["plans"]
    t.finish("plans", _PLANS_NOTE)
    ends = t.drain_ends()
    assert len(ends) == 1 and ends[0]["plans"][0]["id"] == _P1


def test_trail_keeps_clean_hits_and_drops_forged_ones():
    from services.tool_activity import ToolTrail
    trail = ToolTrail()
    trail.observe({"type": "tool_activity", "id": "a", "phase": "start", "kind": "plans", "label": "x"})
    trail.observe({
        "type": "tool_activity", "id": "a", "phase": "end", "ok": True, "summary": "Found 1 plan",
        "plans": [{"id": _P1, "title": "T\nx", "meta": "m"}, {"id": "../x", "title": "bad"}],
    })
    rows = trail.rows()
    assert rows[0]["plans"] == [{"id": _P1, "title": "T x", "meta": "m"}]
    other = ToolTrail()
    other.observe({"type": "tool_activity", "id": "b", "phase": "start", "kind": "search", "label": "x"})
    other.observe({"type": "tool_activity", "id": "b", "phase": "end", "ok": True,
                   "plans": [{"id": _P1, "title": "T"}]})
    assert "plans" not in other.rows()[0]


def test_cap_keeps_a_plans_row_from_the_hidden_middle():
    from services.tool_activity import ToolTrail
    trail = ToolTrail()
    for i in range(60):
        trail.observe({"type": "tool_activity", "id": f"r{i}", "phase": "start",
                       "kind": "plans" if i == 20 else "search", "label": "x"})
        end = {"type": "tool_activity", "id": f"r{i}", "phase": "end", "ok": True}
        if i == 20:
            end["plans"] = [{"id": _P1, "title": "T"}]
        trail.observe(end)
    rows = trail.rows()
    assert len(rows) == 40
    assert any(r.get("plans") for r in rows)
    assert any("more steps" in r["label"] for r in rows)


def test_grok_plans_call_ends_with_hits():
    args = json.dumps({"action": "search", "query": "billing"})
    rounds = [
        [
            _Chunk(_Delta(tool_calls=[_TCDelta(0, id="call_1", name="request_plans", arguments=args)])),
            _Chunk(finish_reason="tool_calls"),
        ],
        [_Chunk(_Delta(content="That is Billing retries.")), _Chunk(finish_reason="stop")],
    ]

    def _execute(*, plans_match=None, **_kw):
        assert plans_match is not None
        return [_PLANS_NOTE.rsplit("\nContinue.", 1)[0]]

    events = _run(rounds, _execute)
    activity = [e for e in events if e["type"] == "tool_activity"]
    starts = [e for e in activity if e["phase"] == "start"]
    ends = [e for e in activity if e["phase"] == "end"]
    assert len(starts) == 1 and len(ends) == 1
    assert starts[0]["kind"] == "plans" and starts[0]["label"] == "Searching your plans"
    assert [h["id"] for h in ends[0]["plans"]] == [_P1, _P2]
