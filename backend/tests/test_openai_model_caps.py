"""OpenAI model capability table + the request shape _chat_create sends for every model.

The expected values in PINNED started from the official model pages, checked 2026-12-07.
A live probe on 2026-12-08 rejected reasoning_effort=max on the GPT-6.2, GPT-6.1, GPT-6 and
GPT-5.6 ids below (the API lists xhigh as the top). Those rows now stop at xhigh. If OpenAI
changes a model, update data/model_capabilities.json AND this table in the same commit.
"""
import datetime as dt
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services import openai_model_caps as caps

TO_XHIGH = ("none", "low", "medium", "high", "xhigh")
NO_NONE = ("low", "medium", "high", "xhigh")
LOW_TO_MAX = ("low", "medium", "high", "xhigh", "max")  # GPT-6.3 Astra: reasoning guide + model page

# model -> (efforts, chat_supported, tools_chat)
PINNED = {
    "gpt-6.3-astra": (LOW_TO_MAX, True, "no"),
    "gpt-6.2-astra": (NO_NONE, True, "no"),
    "gpt-6.2-sol": (NO_NONE, True, "no"),
    "gpt-6.1-sol": (NO_NONE, True, "no"),
    "gpt-6.1-terra": (TO_XHIGH, True, "no"),
    "gpt-6-astra": (NO_NONE, True, "no"),
    "gpt-6-sol": (TO_XHIGH, True, "effort_none"),
    "gpt-6-luna": (TO_XHIGH, True, "effort_none"),
    "gpt-5.6-sol": (TO_XHIGH, True, "effort_none"),
    "gpt-5.6-terra": (TO_XHIGH, True, "effort_none"),
    "gpt-5.6-luna": (TO_XHIGH, True, "effort_none"),
    "gpt-5.5": (TO_XHIGH, True, "effort_none"),
    "gpt-5.5-pro": (("medium", "high", "xhigh"), False, "no"),
    "gpt-5.4": (TO_XHIGH, True, "effort_none"),
    "gpt-5.4-mini": (TO_XHIGH, True, "effort_none"),
    "gpt-5.2": (TO_XHIGH, True, "yes"),
    "gpt-5.2-pro": (("medium", "high", "xhigh"), False, "no"),
    "gpt-5.1": (("none", "low", "medium", "high"), True, "yes"),
    "gpt-5": (("minimal", "low", "medium", "high"), True, "yes"),
    "gpt-4.1": ((), True, "yes"),
    "gpt-4.1-mini": ((), True, "yes"),
}


@pytest.mark.parametrize("model,expected", PINNED.items())
def test_table_matches_docs(model, expected):
    efforts, chat, tools = expected
    c = caps.CAPS[model]
    assert (c.efforts, c.chat, c.tools_chat) == (efforts, chat, tools)


# --- helpers ---------------------------------------------------------------

def test_normalize_alias_snapshot_and_suffix():
    assert caps.normalize_model("gpt-5.6") == "gpt-5.6-sol"          # documented alias for Sol
    assert caps.normalize_model("GPT-5.5-2026-04-23") == "gpt-5.5"   # dated snapshot
    assert caps.normalize_model("gpt-4.1-mini-2025-04-14") == "gpt-4.1-mini"
    assert caps.normalize_model("gpt-6-luna:whatever") == "gpt-6-luna"
    assert caps.normalize_model("grok-4.5") == "grok-4.5"             # not ours: unchanged
    assert caps.normalize_model("") == ""


@pytest.mark.parametrize("model,asked,sent", [
    ("gpt-5.5", "max", "xhigh"),            # 5.5 tops out at xhigh
    ("gpt-5.5", "none", "none"),
    ("gpt-6-astra", "none", "low"),         # astra rejects none
    ("gpt-6.2-sol", "none", "low"),
    ("gpt-6.3-astra", "none", "low"),       # 6.3 Astra efforts are low..max; none is not listed
    ("gpt-6.3-astra", "max", "max"),        # unlike 6.2, max is documented for 6.3
    ("gpt-6.1-sol", "minimal", "low"),
    ("gpt-5.1", "xhigh", "high"),           # 5.1: none/low/medium/high
    ("gpt-5.1", "max", "high"),
    ("gpt-5", "none", "minimal"),           # gpt-5 has minimal, not none
    ("gpt-5.5-pro", "low", "medium"),       # pro: medium/high/xhigh
    ("gpt-5.5-pro", "none", "medium"),
    ("gpt-5.2-pro", "max", "xhigh"),
    ("gpt-5.6-luna", "max", "xhigh"),   # live probe: max is rejected, top is xhigh
    ("gpt-6-luna", "high", "high"),
    ("gpt-5.5", "HIGH", "high"),
])
def test_clamp_effort(model, asked, sent):
    assert caps.clamp_effort(model, asked) == sent


def test_clamp_leaves_unknown_and_undocumented_alone_and_drops_for_non_reasoning():
    assert caps.clamp_effort("gpt-9-future", "max") == "max"       # unknown model: do not alter
    assert caps.clamp_effort("o3", "xhigh") == "xhigh"              # docs silent: do not alter
    assert caps.clamp_effort("gpt-5-mini", "none") == "none"
    assert caps.clamp_effort("gpt-4.1", "low") is None              # no reasoning param at all
    assert caps.clamp_effort("gpt-5.5", None) is None


def test_every_clamped_value_is_accepted_by_the_model():
    for mid, c in caps.CAPS.items():
        if not c.efforts:
            continue
        for asked in caps.LADDER:
            assert caps.clamp_effort(mid, asked) in c.efforts, (mid, asked)


def test_lifecycle_warnings_use_deprecations_page_dates():
    today = dt.date(2026, 12, 7)
    w = caps.lifecycle_warnings(["gpt-4.1", "gpt-5", "o4-mini", "gpt-6-luna", "gpt-5.1"], today=today)
    joined = "\n".join(w)
    assert "gpt-4.1 shuts down on 2027-01-14 (38 days)" in joined
    assert "gpt-5 shuts down on 2026-12-11 (4 days)" in joined
    assert "o4-mini was shut down on 2026-10-23" in joined
    assert "gpt-6-luna" not in joined
    assert "gpt-5.1" not in joined  # 2027-04-01 is outside the 90-day window


# --- coverage guard: the app cannot send an id this table does not know about -------------

def _openai_ids_the_app_can_send():
    from routers.settings import OPENAI_MODELS
    from routers import images as images_router
    from services import pipeline
    ids = {m["id"] for m in OPENAI_MODELS}
    ids |= set(images_router.ALLOWED_IMAGE_MODELS)
    ids |= pipeline.NO_TEMPERATURE_MODELS | pipeline.REASONING_EFFORT_MODELS
    ids |= {"gpt-4.1", "gpt-4.1-mini", "gpt-5.6-terra"}  # hardcoded satellites (QA, memory, search, summaries)
    return sorted(ids)


def test_every_openai_id_the_app_can_send_has_a_capability_entry():
    missing = [m for m in _openai_ids_the_app_can_send() if m not in caps.CAPS]
    assert not missing, f"Add to services/openai_model_caps.py from the model page: {missing}"


def test_reasoning_sets_agree_with_the_table():
    from services import pipeline
    for mid in pipeline.REASONING_EFFORT_MODELS:
        c = caps.CAPS[mid]
        assert c.efforts != (), f"{mid} is in REASONING_EFFORT_MODELS but the docs say it has no reasoning param"
    for mid, c in caps.CAPS.items():
        if c.efforts:  # documented reasoning models must be handled as reasoning models
            assert mid in pipeline.NO_TEMPERATURE_MODELS, mid
            assert mid in pipeline.REASONING_EFFORT_MODELS, mid


# --- the request _chat_create actually sends, for every catalog model ----------------------

class _Completions:
    def __init__(self):
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)

        class _Msg:
            content = "ok"
            tool_calls = None

        class _Choice:
            message = _Msg()
            finish_reason = "stop"

        class _Resp:
            choices = [_Choice()]

        return _Resp()


class _Responses:
    def __init__(self):
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)

        class _Part:
            type = "output_text"
            text = "ok"

        class _Item:
            type = "message"
            content = [_Part()]

        class _Resp:
            id = "r1"
            status = "completed"
            output = [_Item()]
            incomplete_details = None

        return _Resp()


class _Client:
    def __init__(self):
        self.chat = type("C", (), {"completions": _Completions()})()
        self.responses = _Responses()


TOOLS = [{"type": "function", "function": {"name": "t", "description": "d",
                                           "parameters": {"type": "object", "properties": {}}}}]
MSGS = [{"role": "user", "content": "hi"}]


@pytest.fixture()
def pipe(monkeypatch):
    try:
        import services.pipeline as p
    except ModuleNotFoundError as exc:  # pragma: no cover
        pytest.skip(f"dependency unavailable: {exc}")
    state = {"effort": ""}
    real = p.get_setting

    def fake_get_setting(key, default=""):
        if key == "reasoning_effort":
            return state["effort"]
        return real(key, default)

    monkeypatch.setattr(p, "get_setting", fake_get_setting)
    # _chat_create reads get_setting from its own module, not from the facade.
    import services.pipeline.llm_calls as llm_calls
    monkeypatch.setattr(llm_calls, "get_setting", fake_get_setting)
    return p, state


def _catalog_openai_ids():
    from routers.settings import OPENAI_MODELS
    return [m["id"] for m in OPENAI_MODELS]


def _effort_sent(client):
    if client.responses.calls:
        return (client.responses.calls[-1].get("reasoning") or {}).get("effort")
    return client.chat.completions.calls[-1].get("reasoning_effort")


@pytest.mark.parametrize("setting", ["", "none", "low", "high", "xhigh", "max"])
def test_no_catalog_model_is_ever_sent_an_unsupported_effort(pipe, setting):
    p, state = pipe
    state["effort"] = setting
    for mid in _catalog_openai_ids():
        for tools in (None, TOOLS):
            client = _Client()
            p._chat_create(client, mid, MSGS, **({"tools": tools} if tools else {}))
            sent = _effort_sent(client)
            allowed = caps.CAPS[mid].efforts
            assert sent is None or sent in allowed, f"{mid} tools={bool(tools)} setting={setting!r} sent={sent}"


def test_catalog_models_with_tools_use_the_endpoint_the_docs_allow(pipe):
    p, _ = pipe
    for mid in _catalog_openai_ids():
        client = _Client()
        p._chat_create(client, mid, MSGS, tools=TOOLS)
        c = caps.CAPS[mid]
        if c.tools_chat == "no":
            assert client.responses.calls and not client.chat.completions.calls, f"{mid}: tools need /v1/responses"
        elif c.tools_chat == "effort_none":
            if client.chat.completions.calls:  # fallback allowed only with effort none
                assert client.chat.completions.calls[-1].get("reasoning_effort") == "none", mid
        # whichever endpoint was used, nothing may carry effort + tools on chat completions
        for call in client.chat.completions.calls:
            if c.tools_chat != "yes" and call.get("tools"):
                assert call.get("reasoning_effort") in (None, "none"), mid


def test_streaming_with_tools_on_catalog_gpt_models_uses_responses(pipe):
    p, state = pipe
    state["effort"] = "low"
    for mid in _catalog_openai_ids():
        c = caps.CAPS[mid]
        if c.tools_chat not in ("no", "effort_none"):
            continue
        client = _Client()
        stream = p._chat_create(client, mid, MSGS, tools=TOOLS, stream=True)
        assert client.responses.calls and not client.chat.completions.calls, mid
        sent = (client.responses.calls[0].get("reasoning") or {}).get("effort")
        assert sent == "low", mid
        list(stream)


def test_responses_only_pro_model_without_tools_goes_to_responses(pipe):
    p, state = pipe
    state["effort"] = "low"
    client = _Client()
    p._chat_create(client, "gpt-5.5-pro", MSGS)
    assert client.responses.calls and not client.chat.completions.calls
    assert client.responses.calls[0]["reasoning"] == {"effort": "medium"}  # low is not allowed on pro
    with pytest.raises(ValueError):
        p._chat_create(_Client(), "gpt-5.5-pro", MSGS, stream=True)


def test_alias_and_dated_snapshot_get_the_same_shape_as_the_base_model(pipe):
    p, _ = pipe
    for mid in ("gpt-5.6", "gpt-5.6-luna-2026-06-01", "gpt-5.5-2026-04-23"):
        client = _Client()
        p._chat_create(client, mid, MSGS, tools=TOOLS)
        assert client.responses.calls and not client.chat.completions.calls, mid
        client = _Client()
        p._chat_create(client, mid, MSGS)
        call = client.chat.completions.calls[0]
        assert "temperature" not in call and call.get("max_completion_tokens"), mid


def test_non_reasoning_models_keep_temperature_and_get_no_effort(pipe):
    p, state = pipe
    state["effort"] = "high"
    for mid in ("gpt-4.1", "gpt-4.1-mini"):
        client = _Client()
        p._chat_create(client, mid, MSGS, temperature=0.1)
        call = client.chat.completions.calls[0]
        assert call["temperature"] == 0.1 and "reasoning_effort" not in call
