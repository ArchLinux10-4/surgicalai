"""The agent is told how to begin a change, and only names tools it can call."""
from services.agent_tool_spec import start_text
from services.grok_agent_tools import build_grok_system_suffix


def test_names_only_offered_tools():
    bare = start_text("function")
    assert "request_file" in bare
    assert "request_repo" not in bare and "read_lints" not in bare
    assert "request_plans" not in bare and "run_local" not in bare

    full = start_text("function", repo=True, plans=True, local=True)
    for name in ("request_repo read_repo_file", "find_files", "read_lints",
                 "request_plans", "run_local"):
        assert name in full


def test_tag_and_function_forms_have_the_same_shape():
    for kw in ({}, {"repo": True, "plans": True, "local": True}):
        assert start_text("tag", **kw).count("\n") == start_text("function", **kw).count("\n")
    assert "<file_request>" in start_text("tag")
    assert "<" not in start_text("function")


def test_open_folder_file_is_routed_to_repo_tools_not_request_file():
    text = start_text("function", repo=True)
    assert "A file in the open folder: request_repo read_repo_file" in text


def test_several_symbols_in_one_loaded_file_are_not_a_plan():
    text = start_text("function")
    assert "one write_surgical_edit per symbol, even for several symbols in the same file" in text
    assert "you have not loaded" in text


def _suffix(**kw):
    return build_grok_system_suffix(**kw)


def test_native_edit_suffix_includes_the_start_block_only_when_editing():
    edit = _suffix(mode="edit", wants_edit=True, repo_enabled=True)
    assert "How to start a change." in edit
    assert edit.index("How to start a change.") < edit.index("How to point at the code you change.")
    assert "How to start a change." not in _suffix(mode="ask", wants_edit=False)


def test_plan_tool_description_forbids_a_plan_for_a_loaded_file():
    from services.grok_agent_tools import build_grok_agent_tools
    tools = build_grok_agent_tools("edit")
    desc = next(t for t in tools if t["function"]["name"] == "write_edit_plan")["function"]["description"]
    assert "Do NOT use it for a file you have already loaded" in desc
    assert "one write_surgical_edit call per symbol" in desc
