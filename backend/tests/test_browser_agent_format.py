"""use_browser snapshot rendering and elision."""
import copy

from services.browser_agent import format as fmt


def _page(lines=None):
    return fmt.render_page({"lines": lines or ['- button "Go" [ref=e1]'], "title": "T", "url": "http://a"}, "http://a")


def test_render_has_markers_and_header():
    text = _page()
    assert text.startswith("URL: http://a\nTitle: T\n")
    assert fmt.SNAP_OPEN in text and fmt.SNAP_CLOSE in text
    assert "untrusted" in text


def test_render_empty_and_truncated():
    assert "no interactive elements" in fmt.render_page({"lines": []})
    assert "cut short" in fmt.render_page({"lines": ["- text \"x\""], "truncated": True})


def test_elide_replaces_in_user_and_tool_roles_and_is_idempotent():
    messages = [
        {"role": "user", "content": "hi"},
        {"role": "user", "content": "OK click.\n" + _page()},
        {"role": "tool", "tool_call_id": "c1", "content": _page(['- link "x" [ref=e9]'])},
        {"role": "assistant", "content": [{"type": "text", "text": fmt.SNAP_OPEN + "x" + fmt.SNAP_CLOSE}]},
    ]
    before = copy.deepcopy(messages)
    once = fmt.elide_old_snapshots(messages)
    assert messages == before                       # input not mutated
    assert fmt.ELIDED in once[1]["content"] and "ref=e1" not in once[1]["content"]
    assert fmt.ELIDED in once[2]["content"]
    assert once[0] is messages[0]                   # untouched messages are the same objects
    assert once[3] == messages[3]                   # list content left alone
    twice = fmt.elide_old_snapshots(once)
    assert twice == once
    assert twice[1] is once[1]                      # already-elided messages are not rewritten


def test_render_says_which_way_to_scroll():
    text = fmt.render_page({"lines": ['- link "x" [ref=e5]'], "truncated": True, "above": 120, "below": 300})
    assert "120 elements higher up" in text and "scroll up" in text
    assert "300 more elements further down" in text and "scroll down" in text
    assert text.index("120 elements") < text.index('link "x"') < text.index("300 more")
    only_above = fmt.render_page({"lines": ['- link "x" [ref=e5]'], "truncated": True, "above": 7})
    assert "7 elements higher up" in only_above and "cut short" not in only_above
