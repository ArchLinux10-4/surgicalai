"""use_browser model-facing text and schema."""
from services.browser_agent import constants, spec


def test_tag_form_has_a_json_example():
    text = spec.browser_text("tag", "edit")
    assert '<browser_cli>{"action":' in text
    assert text.lstrip().startswith("use_browser")


def test_function_form_has_no_angle_brackets():
    for mode in ("edit", "agent", "ask", "plan"):
        assert "<" not in spec.browser_text("function", mode)


def test_sections_are_labelled():
    text = spec.browser_text("tag", "edit")
    for label in ("WHAT IT IS", "ACTIONS", "HOW TO USE", "APPROVAL", "YOU CANNOT", "SAFETY", "LIMITS"):
        assert label in text


def test_edit_text_names_every_action():
    text = spec.browser_text("tag", "edit")
    for action in spec.actions_for("edit"):
        assert action in text, action


def test_ask_text_and_enum_are_read_only():
    text = spec.browser_text("tag", "ask")
    assert "Ask and Plan can only read" in text
    assert "HOW TO USE" not in text
    for mode in ("ask", "plan"):
        enum = spec.function_schema(mode)["function"]["parameters"]["properties"]["action"]["enum"]
        assert enum == list(constants.READ_ACTIONS)
        assert "screenshot" not in enum and "click" not in enum


def test_schema_enum_matches_actions_for():
    schema = spec.function_schema("edit")["function"]
    assert schema["name"] == "use_browser"
    assert schema["parameters"]["required"] == ["action"]
    assert schema["parameters"]["properties"]["action"]["enum"] == list(spec.actions_for("edit"))
