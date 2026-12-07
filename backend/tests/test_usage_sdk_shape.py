import inspect
import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


def test_anthropic_async_stream_shape():
    import anthropic
    from anthropic.resources.messages import AsyncMessages
    assert not inspect.iscoroutinefunction(AsyncMessages.stream)
    import openai
    from openai.resources.chat.completions import Completions, AsyncCompletions
    assert callable(getattr(Completions, "create", None))
    assert callable(getattr(AsyncCompletions, "create", None))
    from openai.resources.responses import Responses
    assert callable(getattr(Responses, "create", None))