from services.edit_intent import message_wants_edit


def test_diagram_phrases_are_not_edits():
    for text in (
        "draw a flowchart of how login works",
        "create a flowchart of how login works",
        "make a sequence diagram for the upload flow",
        "show me a diagram of how login works",
    ):
        assert message_wants_edit(text) is False


def test_mixed_edit_and_diagram_stays_edit():
    assert message_wants_edit("add a login button and draw a flowchart") is True


def test_diagram_component_not_confused():
    assert message_wants_edit("add a diagram component to the page") is True


def test_answer_only_forces_non_edit():
    assert message_wants_edit("fix the bug", answer_only=True) is False


def test_agent_task_stays_edit_without_answer_only():
    assert message_wants_edit(
        "draw a flowchart of login", is_agent_task=True,
    ) is True