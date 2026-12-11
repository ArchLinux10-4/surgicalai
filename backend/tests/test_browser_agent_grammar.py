"""use_browser call grammar."""
import json

from services.browser_agent import grammar
from services.browser_agent.constants import ALL_ACTIONS, TYPE_MAX_CHARS

_VALID = {
    "snapshot": {"action": "snapshot"},
    "console": {"action": "console"},
    "network": {"action": "network"},
    "dom": {"action": "dom", "ref": "e3"},
    "tabs": {"action": "tabs"},
    "screenshot": {"action": "screenshot"},
    "wait": {"action": "wait", "ms": 500},
    "navigate": {"action": "navigate", "url": "https://example.com"},
    "back": {"action": "back"},
    "forward": {"action": "forward"},
    "reload": {"action": "reload"},
    "click": {"action": "click", "ref": "e12"},
    "type": {"action": "type", "ref": "e4", "text": "hello"},
    "press": {"action": "press", "key": "Enter"},
    "select": {"action": "select", "ref": "e5", "value": "b"},
    "scroll": {"action": "scroll", "direction": "down"},
    "tab_new": {"action": "tab_new"},
    "tab_switch": {"action": "tab_switch", "index": 1},
    "tab_close": {"action": "tab_close", "index": 1},
}


def test_every_action_has_a_valid_example():
    assert set(_VALID) == set(ALL_ACTIONS)
    for action, args in _VALID.items():
        call = grammar.from_args(args)
        assert "_invalid" not in call, (action, call)
        assert call["action"] == action


def test_missing_required_field():
    assert "needs ref" in grammar.from_args({"action": "click"})["_invalid"]
    assert "needs url" in grammar.from_args({"action": "navigate"})["_invalid"]
    assert "needs index" in grammar.from_args({"action": "tab_switch"})["_invalid"]


def test_bad_ref_and_key_and_action():
    assert "_invalid" in grammar.from_args({"action": "click", "ref": "button"})
    assert "_invalid" in grammar.from_args({"action": "press", "key": "F13"})
    assert "_invalid" in grammar.from_args({"action": "evaluate"})
    assert "_invalid" in grammar.from_args("snapshot")


def test_type_with_empty_text_is_valid():
    call = grammar.from_args({"action": "type", "ref": "e1", "text": ""})
    assert "_invalid" not in call
    assert call["text"] == ""


def test_dom_needs_ref_or_selector():
    assert "_invalid" in grammar.from_args({"action": "dom"})
    assert "_invalid" not in grammar.from_args({"action": "dom", "selector": "main"})


def test_text_is_capped_and_numbers_clamped():
    call = grammar.from_args({"action": "type", "ref": "e1", "text": "x" * (TYPE_MAX_CHARS + 50)})
    assert len(call["text"]) == TYPE_MAX_CHARS
    assert grammar.from_args({"action": "wait", "ms": 10**9})["ms"] == 10_000
    assert grammar.from_args({"action": "scroll", "amount": 99})["amount"] == 10
    assert grammar.from_args({"action": "tab_close", "index": -4}).get("_invalid")


def test_parse_body():
    ok = grammar.parse_body(json.dumps({"action": "click", "ref": "e2"}))
    assert ok["ref"] == "e2"
    assert grammar.parse_body("click e2")["_invalid"].startswith("BAD_CALL")
    assert grammar.parse_body(None)["_invalid"].startswith("BAD_CALL")
    assert grammar.parse_body("[1]")["_invalid"].startswith("BAD_CALL")


def test_flag_defaults():
    call = grammar.from_args({"action": "type", "ref": "e1", "text": "a"})
    assert call["clear"] is True and call["snap"] is True and call["submit"] is False
