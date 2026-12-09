"""Unit tests for the Grok native tool-calling adapter (grok_agent_tools).

Run from backend/:  pytest tests/test_grok_agent_tools.py
"""
import json
import pytest

from services import grok_agent_tools as gat


# ── Fakes that mimic the OpenAI/xAI streamed SDK delta objects ──────────────
class FakeFunction:
    def __init__(self, name=None, arguments=None):
        self.name = name
        self.arguments = arguments


class FakeToolCallDelta:
    def __init__(self, index, id=None, name=None, arguments=None):
        self.index = index
        self.id = id
        self.function = FakeFunction(name, arguments)


def _logs():
    """Return (dlog, events) where events collects every logged event name."""
    events = []

    def dlog(event, **kw):
        events.append(event)
    return dlog, events


# ─────────────────────────────────────────────────────────────────────────────
# build_grok_agent_tools — schema/mode gates
# ─────────────────────────────────────────────────────────────────────────────
def test_edit_mode_has_write_tools():
    dlog, events = _logs()
    tools = gat.build_grok_agent_tools("edit", dlog=dlog)
    names = {t["function"]["name"] for t in tools}
    assert gat.TOOL_WRITE_SURGICAL_EDIT in names
    assert gat.TOOL_WRITE_NEW_FILE in names
    assert gat.TOOL_WRITE_EDIT_PLAN in names
    assert gat.TOOL_REQUEST_FILE in names
    assert gat.TOOL_REQUEST_SEARCH in names
    assert gat.TOOL_REPORT_BLOCKED in names
    # gated off by default
    assert gat.TOOL_REQUEST_GITHUB not in names
    assert gat.TOOL_REQUEST_HISTORY not in names
    assert "grok_build_tools_entry" in events and "grok_build_tools_done" in events


def test_agent_mode_same_as_edit_plus_gated():
    tools = gat.build_grok_agent_tools("agent", github_enabled=True, history_enabled=True)
    names = {t["function"]["name"] for t in tools}
    assert gat.TOOL_REQUEST_GITHUB in names
    assert gat.TOOL_REQUEST_HISTORY in names
    assert gat.TOOL_WRITE_SURGICAL_EDIT in names


def test_ask_plan_modes_have_no_write_tools():
    for mode in ("ask", "plan"):
        tools = gat.build_grok_agent_tools(mode)
        names = {t["function"]["name"] for t in tools}
        assert gat.TOOL_WRITE_SURGICAL_EDIT not in names
        assert gat.TOOL_WRITE_NEW_FILE not in names
        assert gat.TOOL_WRITE_EDIT_PLAN not in names
        # read tools still present
        assert gat.TOOL_REQUEST_FILE in names
        assert gat.TOOL_REQUEST_SEARCH in names


def test_all_schemas_are_valid_openai_function_shape():
    tools = gat.build_grok_agent_tools("agent", github_enabled=True, history_enabled=True)
    for t in tools:
        assert t["type"] == "function"
        fn = t["function"]
        assert isinstance(fn["name"], str) and fn["name"]
        assert isinstance(fn["description"], str) and fn["description"]
        params = fn["parameters"]
        assert params["type"] == "object"
        assert "properties" in params
        assert isinstance(params.get("required", []), list)
    # tool names must not collide with xAI reserved built-ins
    names = {t["function"]["name"] for t in tools}
    assert not (names & {"web_search", "x_search", "code_execution", "code_interpreter"})


# ─────────────────────────────────────────────────────────────────────────────
# StreamedToolCallAccumulator — fragmented, indexed deltas
# ─────────────────────────────────────────────────────────────────────────────
def test_accumulator_merges_fragments_by_index():
    dlog, events = _logs()
    acc = gat.StreamedToolCallAccumulator(dlog=dlog)
    # first fragment: id + name + args prefix
    acc.add_delta([FakeToolCallDelta(0, id="call_abc", name="write_surgical_edit",
                                     arguments='{"filename":"a.py",')])
    # later fragments: args only, no id/name
    acc.add_delta([FakeToolCallDelta(0, arguments='"symbol":"foo",')])
    acc.add_delta([FakeToolCallDelta(0, arguments='"description":"d","new_code":"x=1"}')])
    calls = acc.finalize()
    assert len(calls) == 1
    assert calls[0]["id"] == "call_abc"
    assert calls[0]["name"] == "write_surgical_edit"
    parsed = json.loads(calls[0]["arguments"])
    assert parsed["filename"] == "a.py"
    assert parsed["new_code"] == "x=1"
    assert "grok_tc_finalize" in events


def test_accumulator_multiple_parallel_calls():
    acc = gat.StreamedToolCallAccumulator()
    acc.add_delta([FakeToolCallDelta(0, id="c0", name="write_surgical_edit", arguments='{"a":')])
    acc.add_delta([FakeToolCallDelta(1, id="c1", name="write_new_file", arguments='{"b":')])
    acc.add_delta([FakeToolCallDelta(0, arguments='1}')])
    acc.add_delta([FakeToolCallDelta(1, arguments='2}')])
    calls = acc.finalize()
    assert [c["id"] for c in calls] == ["c0", "c1"]
    assert json.loads(calls[0]["arguments"]) == {"a": 1}
    assert json.loads(calls[1]["arguments"]) == {"b": 2}


def test_accumulator_synthesizes_missing_id():
    acc = gat.StreamedToolCallAccumulator()
    acc.add_delta([FakeToolCallDelta(0, name="request_file", arguments='{"filenames":["x"]}')])
    calls = acc.finalize()
    assert calls[0]["id"]  # non-empty synthesized id


def test_accumulator_handles_dict_deltas():
    acc = gat.StreamedToolCallAccumulator()
    acc.add_delta([{"index": 0, "id": "d0", "function": {"name": "report_blocked",
                                                         "arguments": '{"reason":"x"}'}}])
    calls = acc.finalize()
    assert calls[0]["name"] == "report_blocked"


def test_accumulator_returns_newly_named_once():
    """First fragment that carries a name is reported; later arg-only deltas are not."""
    acc = gat.StreamedToolCallAccumulator()
    first = acc.add_delta([FakeToolCallDelta(0, id="c0", name="request_search",
                                             arguments='{"terms":[')])
    assert first == ["request_search"]
    second = acc.add_delta([FakeToolCallDelta(0, arguments='"auth"]}')])
    assert second == []
    # Whole-chunk second parallel call reports its name once.
    third = acc.add_delta([FakeToolCallDelta(1, id="c1", name="request_file",
                                             arguments='{"filenames":["a.py"]}')])
    assert third == ["request_file"]
    # Re-sending the same name on an already-named index must not re-notify.
    fourth = acc.add_delta([FakeToolCallDelta(1, name="request_file")])
    assert fourth == []


def test_accumulator_empty_delta_returns_empty_list():
    acc = gat.StreamedToolCallAccumulator()
    assert acc.add_delta(None) == []
    assert acc.add_delta([]) == []


def test_aiter_sync_yields_each_item_without_holding_the_rest():
    import asyncio

    seen = []

    async def _run():
        async for item in gat.aiter_sync(iter(["think", "tool"])):
            seen.append(item)

    asyncio.run(_run())
    assert seen == ["think", "tool"]


def test_format_tool_call_progress_known_and_unknown():
    assert gat.format_tool_call_progress("request_search") == "Calling request_search…"
    assert gat.format_tool_call_progress("") == "Calling tool…"
    assert gat.format_tool_call_progress("custom_tool") == "Calling custom tool…"


def test_extract_reasoning_delta_from_dict_and_object():
    assert gat.extract_reasoning_delta({"reasoning_content": "step 1"}) == "step 1"
    assert gat.extract_reasoning_delta({"reasoning": "alt"}) == "alt"
    assert gat.extract_reasoning_delta({"content": "nope"}) == ""
    assert gat.extract_reasoning_delta(None) == ""

    class _D:
        reasoning_content = "from attr"
    assert gat.extract_reasoning_delta(_D()) == "from attr"

    class _Extra:
        model_extra = {"reasoning_content": "from extra"}
    assert gat.extract_reasoning_delta(_Extra()) == "from extra"


def test_summarize_translation_progress_shapes():
    tr = gat.TranslationResult()
    assert gat.summarize_translation_progress(tr) == ""
    tr.edit_json_strings = ["{}"]
    tr.new_file_json_strings = ["{}", "{}"]
    tr.edit_plan = [{"filename": "a.py", "symbol": "f", "description": "d"}]
    tr.context_request = ("search", "{}")
    msg = gat.summarize_translation_progress(tr)
    assert "1 edit" in msg
    assert "2 new files" in msg
    assert "plan" in msg
    assert "fetching search" in msg
    tr2 = gat.TranslationResult()
    tr2.blocked_reason = "nope"
    assert "blocked" in gat.summarize_translation_progress(tr2)


# ─────────────────────────────────────────────────────────────────────────────
# translate_tool_calls — each tool type -> producer shapes
# ─────────────────────────────────────────────────────────────────────────────
def _call(name, args, cid="c1"):
    return {"id": cid, "name": name,
            "arguments": args if isinstance(args, str) else json.dumps(args)}


def test_translate_surgical_edit_appends_json_string():
    dlog, events = _logs()
    args = {"filename": "app.py", "symbol": "run", "description": "fix",
            "new_code": "def run():\n    return 1", "old_code": "def run(): pass"}
    res = gat.translate_tool_calls([_call("write_surgical_edit", args)], dlog=dlog)
    assert len(res.edit_json_strings) == 1
    # exactly the shape edit_blocks_raw expects: a JSON string decoding to the args
    decoded = json.loads(res.edit_json_strings[0])
    assert decoded["filename"] == "app.py"
    assert decoded["new_code"].startswith("def run()")
    assert res.produced_any()
    assert "grok_translate_surgical_edit" in events


def test_translate_surgical_edit_missing_new_code_is_error():
    res = gat.translate_tool_calls([_call("write_surgical_edit",
                                          {"filename": "a.py", "symbol": "s", "description": "d"})])
    assert not res.edit_json_strings
    assert res.errors and "new_code" in res.errors[0][1]


def test_translate_new_file():
    args = {"filename": "new.ts", "language": "typescript", "summary": "s",
            "content": "export const x = 1;"}
    res = gat.translate_tool_calls([_call("write_new_file", args)])
    assert len(res.new_file_json_strings) == 1
    assert json.loads(res.new_file_json_strings[0])["content"].startswith("export")


def test_translate_new_file_missing_content_is_error():
    res = gat.translate_tool_calls([_call("write_new_file",
                                          {"filename": "n.ts", "language": "ts", "summary": "s"})])
    assert not res.new_file_json_strings
    assert res.errors


def test_translate_edit_plan_to_list():
    args = {"steps": [
        {"filename": "a.py", "symbol": "f", "description": "d1"},
        {"filename": "b.py", "symbol": "g", "description": "d2"},
        {"symbol": "no_filename"},  # dropped
    ]}
    res = gat.translate_tool_calls([_call("write_edit_plan", args)])
    assert isinstance(res.edit_plan, list)
    assert len(res.edit_plan) == 2
    assert res.edit_plan[0]["filename"] == "a.py"


def test_translate_request_file_context_tuple():
    res = gat.translate_tool_calls([_call("request_file", {"filenames": ["a.py", "b.py"]})])
    assert res.context_request is not None
    kind, body = res.context_request
    assert kind == "filereq"
    assert json.loads(body) == ["a.py", "b.py"]
    assert res.context_call_id == "c1"


def test_translate_request_search_context_tuple():
    res = gat.translate_tool_calls([_call("request_search",
                                          {"terms": ["foo", "bar"], "reason": "why"})])
    kind, body = res.context_request
    assert kind == "search"
    payload = json.loads(body)
    assert payload["terms"] == ["foo", "bar"]
    assert payload["reason"] == "why"


def test_translate_request_github_context_tuple():
    res = gat.translate_tool_calls([_call("request_github",
                                          {"tool": "read_file", "args": {"path": "x"}})])
    kind, body = res.context_request
    assert kind == "github"
    payload = json.loads(body)
    assert payload["tool"] == "read_file"
    assert payload["args"] == {"path": "x"}


def test_request_github_schema_matches_the_shared_catalogue():
    from services.github_tool_spec import ALL_TOOL_NAMES
    schema = gat._schema_request_github()
    tool = schema["function"]["parameters"]["properties"]["tool"]
    assert tool["enum"] == list(ALL_TOOL_NAMES)
    desc = tool["description"] + schema["function"]["description"]
    assert "path_prefix" in desc
    assert "path?" not in desc
    assert "provider" in desc
    assert schema["function"]["parameters"]["required"] == ["tool"]


def test_translate_request_history_context_tuple():
    res = gat.translate_tool_calls([_call("request_history",
                                          {"filename": "a.py", "query": "old"})])
    kind, body = res.context_request
    assert kind == "history"
    payload = json.loads(body)
    assert payload["filename"] == "a.py"
    assert payload["query"] == "old"


def test_request_history_schema_forwards_new_fields_only_when_sent():
    schema = gat._schema_request_history()["function"]["parameters"]
    assert schema["required"] == ["filename"]
    props = schema["properties"]
    assert props["view"]["enum"] == ["list", "diff"]
    assert "version" in props and "compare_to" in props
    assert props["compare_to"]["type"] == "integer"
    kind, body = gat._context_body("request_history", {
        "filename": "a.py", "view": "diff", "version": "last", "compare_to": 2,
    })
    assert kind == "history"
    assert json.loads(body) == {
        "filename": "a.py", "view": "diff", "version": "last", "compare_to": 2,
    }
    kind, plain = gat._context_body("request_history", {"filename": "a.py", "query": "old"})
    assert json.loads(plain) == {"filename": "a.py", "query": "old"}


def test_translate_report_blocked_terminal():
    res = gat.translate_tool_calls([_call("report_blocked", {"reason": "need file X"})])
    assert res.blocked_reason == "need file X"
    assert res.produced_any()


def test_web_search_guidance_includes_todays_date():
    import datetime
    today = datetime.date.today().isoformat()
    off = gat.build_grok_system_suffix("plan", websearch_enabled=False)
    on = gat.build_grok_system_suffix("plan", websearch_enabled=True)
    instruction = gat.build_grok_agent_instruction("edit", websearch_enabled=True)
    assert today not in off
    assert f"Today's date is {today}" in on
    assert "Trust them over memory" in on
    assert f"Today's date is {today}" in instruction


def test_translate_only_first_context_request_dispatched():
    calls = [
        _call("request_search", {"terms": ["a"]}, cid="c1"),
        _call("request_file", {"filenames": ["b.py"]}, cid="c2"),
    ]
    events = []
    res = gat.translate_tool_calls(calls, dlog=lambda event, **kw: events.append((event, kw)))
    assert res.context_request[0] == "search"      # first wins
    assert res.context_call_id == "c1"
    assert res.kept_context_tool == "request_search"
    assert any(cid == "c2" for cid, _ in res.errors)  # second recorded as no-op
    ignored = [kw for event, kw in events if event == "grok_translate_extra_context_ignored"]
    assert ignored and ignored[0]["kept_tool"] == "request_search"
    assert ignored[0]["tool_name"] == "request_file"


def test_translate_same_search_calls_are_merged():
    calls = [
        _call("request_search", {"terms": ["alpha"]}, cid="c1"),
        _call("request_search", {"terms": ["beta", "alpha"]}, cid="c2"),
    ]
    events = []
    res = gat.translate_tool_calls(calls, dlog=lambda event, **kw: events.append((event, kw)))
    assert res.errors == []
    kind, body = res.context_request
    assert kind == "search"
    assert json.loads(body)["terms"] == ["alpha", "beta"]
    assert any(event == "grok_translate_context_merged" for event, _kw in events)


def test_translate_multiple_writes_all_collected():
    calls = [
        _call("write_surgical_edit",
              {"filename": "a.py", "symbol": "s1", "description": "d",
               "new_code": "x=1"}, cid="c1"),
        _call("write_surgical_edit",
              {"filename": "b.py", "symbol": "s2", "description": "d",
               "new_code": "y=2"}, cid="c2"),
    ]
    res = gat.translate_tool_calls(calls)
    assert len(res.edit_json_strings) == 2


def test_translate_malformed_json_is_error_not_crash():
    res = gat.translate_tool_calls([_call("write_surgical_edit", '{"filename": "a.py", broken')])
    assert not res.edit_json_strings
    assert res.errors


def test_translate_html_entity_encoded_arguments():
    # xAI has been observed HTML-entity-encoding argument strings.
    raw = json.dumps({"filename": "a.py", "symbol": "run", "description": "use && and quotes",
                      "new_code": 'if a && b: print("x")'})
    encoded = raw.replace("&", "&amp;").replace('"', "&quot;")
    res = gat.translate_tool_calls([_call("write_surgical_edit", encoded)])
    # grok_provider.parse_tool_call_arguments should HTML-decode and parse it.
    assert len(res.edit_json_strings) == 1, f"errors={res.errors}"
    decoded = json.loads(res.edit_json_strings[0])
    assert "&&" in decoded["new_code"]


def test_translate_unknown_tool_is_error():
    res = gat.translate_tool_calls([_call("totally_made_up", {"x": 1})])
    assert res.errors
    assert not res.produced_any()


# ─────────────────────────────────────────────────────────────────────────────
# Native tool-result conversation messages
# ─────────────────────────────────────────────────────────────────────────────
def test_assistant_tool_calls_message_never_null_content():
    calls = [{"id": "c1", "name": "request_file", "arguments": '{"filenames":["a"]}'}]
    msg = gat.build_assistant_tool_calls_message(None, calls)
    assert msg["role"] == "assistant"
    assert msg["content"] == ""  # xAI 400s on null content + tool_calls
    assert msg["tool_calls"][0]["id"] == "c1"
    assert msg["tool_calls"][0]["type"] == "function"
    assert msg["tool_calls"][0]["function"]["name"] == "request_file"


def test_tool_result_messages_one_per_call_with_matching_ids():
    calls = [
        {"id": "c1", "name": "write_surgical_edit", "arguments": "{}"},
        {"id": "c2", "name": "request_file", "arguments": "{}"},
    ]
    results = {"c1": "Surgical edit recorded."}
    msgs = gat.build_tool_result_messages(calls, results, context_call_id="c2",
                                          context_result="FILE CONTENTS HERE")
    assert [m["tool_call_id"] for m in msgs] == ["c1", "c2"]
    assert all(m["role"] == "tool" for m in msgs)
    assert msgs[0]["content"] == "Surgical edit recorded."
    assert msgs[1]["content"] == "FILE CONTENTS HERE"


def test_normalize_dispatch_pair_rewrites_echo_into_native():
    dlog, events = _logs()
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "do it"},
        {"role": "assistant", "content": "searching..."},   # echo
        {"role": "user", "content": "Here are the search results: ..."},  # observation
    ]
    native_turn = {
        "calls": [{"id": "s1", "name": "request_search", "arguments": '{"terms":["x"]}'}],
        "results_by_id": {},
        "context_call_id": "s1",
        "assistant_text": "searching...",
    }
    rebuilt = gat.normalize_dispatch_pair(messages, native_turn, dlog=dlog)
    # last two (echo+observation) replaced by assistant(tool_calls)+tool result
    assert rebuilt[-2]["role"] == "assistant"
    assert rebuilt[-2]["tool_calls"][0]["id"] == "s1"
    assert rebuilt[-1]["role"] == "tool"
    assert rebuilt[-1]["tool_call_id"] == "s1"
    assert "search results" in rebuilt[-1]["content"]
    assert "grok_normalize_applied" in events


def test_normalize_dispatch_pair_no_calls_is_noop():
    messages = [{"role": "user", "content": "x"}]
    out = gat.normalize_dispatch_pair(messages, {"calls": []})
    assert out == messages


# ─────────────────────────────────────────────────────────────────────────────
# System-prompt projection
# ─────────────────────────────────────────────────────────────────────────────
def test_system_suffix_edit_mentions_native_tools_not_tags():
    suffix = gat.build_grok_system_suffix("edit")
    assert "write_surgical_edit" in suffix
    assert "NATIVE TOOL" in suffix
    # Grok is told to call functions. The suffix no longer shows tag syntax
    # or tells the model to ignore an earlier tag protocol.
    assert "<surgical_edit>" not in suffix
    assert "IGNORE" not in suffix
    assert "Do not write XML tags." in suffix


def test_system_suffix_ask_has_no_write_tools():
    suffix = gat.build_grok_system_suffix("ask")
    assert "write_surgical_edit" not in suffix
    assert "request_file" in suffix


def test_agent_instruction_edit_mode_is_native():
    instr = gat.build_grok_agent_instruction("edit")
    assert "write_surgical_edit" in instr
    assert "report_blocked" in instr


# ─────────────────────────────────────────────────────────────────────────────
# Logging contract — every public fn logs entry/success
# ─────────────────────────────────────────────────────────────────────────────
def test_every_public_fn_logs():
    dlog, events = _logs()
    gat.build_grok_agent_tools("edit", dlog=dlog)
    gat.translate_tool_calls([_call("request_file", {"filenames": ["a"]})], dlog=dlog)
    gat.build_grok_system_suffix("edit", dlog=dlog)
    gat.build_grok_agent_instruction("edit", dlog=dlog)
    for expected in ("grok_build_tools_entry", "grok_translate_entry",
                     "grok_translate_done", "grok_system_suffix_built",
                     "grok_agent_instruction_built"):
        assert expected in events, f"missing log {expected}"


def test_translate_two_sheet_reads_merge():
    inspect_a = json.dumps({"action": "inspect", "file": "a.xlsx"})
    query_b = json.dumps({"action": "query", "file": "a.xlsx", "sql": "SELECT 1"})
    merged = gat._merge_same_context(
        "sheet", inspect_a, gat.TOOL_REQUEST_SHEET, json.loads(query_b),
    )
    assert merged
    body = json.loads(merged)
    assert body["action"] == "batch"
    assert len(body["requests"]) == 2


def test_translate_sheet_write_not_merged():
    inspect_a = json.dumps({"action": "inspect", "file": "a.xlsx"})
    edit_b = {"action": "edit", "file": "a.xlsx", "ops": []}
    assert gat._merge_same_context("sheet", inspect_a, gat.TOOL_REQUEST_SHEET, edit_b) is None


def test_read_browser_is_off_unless_enabled_and_maps_to_browser_kind():
    off = {t["function"]["name"] for t in gat.build_grok_agent_tools("agent")}
    on = {t["function"]["name"] for t in gat.build_grok_agent_tools("ask", browser_enabled=True)}
    assert "read_browser" not in off
    assert "read_browser" in on
    kind, body = gat._context_body("read_browser", {"tab": 1})
    assert kind == "browser"
    assert json.loads(body) == {"tab": 1}
