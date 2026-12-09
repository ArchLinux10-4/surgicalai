from services.agent_tool_spec import sheet_text

ACTIONS = ("inspect", "query", "transform", "edit", "create")


def test_sheet_text_lists_actions():
    tag = sheet_text("tag")
    fn = sheet_text("function")
    for action in ACTIONS:
        assert action in tag.lower()
        assert action in fn.lower()


def test_sheet_text_lists_limits():
    for phrase in ("pivot", "UNTRUSTED", "TRY_CAST", "allow_lossy"):
        assert phrase.lower() in sheet_text("tag").lower() or phrase in sheet_text("tag")