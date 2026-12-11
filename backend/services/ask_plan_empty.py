"""What Ask/Plan says when a model round comes back with no text."""

_MAX_TOKENS = (
    "This model hit its output limit before writing any text. "
    "Ask for one part at a time, or pick a model with a larger output budget."
)
_REFUSAL = "The model declined to answer this request."
_EMPTY = (
    "The model returned an empty response, so nothing was searched or read. "
    "This is not a search limit. Send the message again."
)


def empty_answer_text(stop_reason=None) -> str:
    if stop_reason == "max_tokens":
        return _MAX_TOKENS
    if stop_reason == "refusal":
        return _REFUSAL
    return _EMPTY


def is_empty_answer(text: str) -> bool:
    """True for a blank reply or one of the texts above."""
    body = (text or "").strip()
    return not body or body in (_MAX_TOKENS, _REFUSAL, _EMPTY)
