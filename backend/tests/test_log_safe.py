"""L11 helpers: bounded text, exception context, rate-limited swallowed-exception log."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import log_safe  # noqa: E402

IMPORT_LINE = ("import { messageTitle, newPastedId, parsePastedBlocks, serializePastedBlocks, shouldPillPaste, "
               "stripPastedMarkers, pastedTotalChars, PASTE_WARN_CHARS, type PastedBlock } from '../lib/pastedBlocks'")


def test_strip_code_hides_fences_and_long_lines():
    reply = "I will not change it.\n```ts\nconst a = 1\n```\n" + IMPORT_LINE
    out = log_safe.strip_code(reply)
    assert "const a" not in out and "pastedBlocks" not in out
    assert "[code" in out and out.startswith("I will not change it.")


def test_safe_excerpt_is_bounded():
    text = "word " * 500
    out = log_safe.safe_excerpt(text, head=50, tail=20)
    assert len(out) <= 50 + 20 + 5
    assert log_safe.clip("abcdef", 4) == "abc\u2026"
    assert log_safe.clip(None) == ""


def test_exc_fields_names_the_repo_frame():
    def inner():
        raise ValueError("boom")

    try:
        inner()
    except ValueError as e:
        f = log_safe.exc_fields(e)
    assert f["exc_type"] == "ValueError"
    assert "test_log_safe.py:inner:" in f["where"]
    assert log_safe.exc_fields(None) == {}


def test_exc_fields_reports_cause():
    try:
        try:
            raise KeyError("k")
        except KeyError as e:
            raise RuntimeError("wrapped") from e
    except RuntimeError as e:
        assert log_safe.exc_fields(e)["cause"] == "KeyError"


def test_log_swallowed_is_rate_limited_per_site(monkeypatch):
    import debug_events
    sent = []
    monkeypatch.setattr(debug_events, "emit", lambda event, **kw: sent.append((event, kw)))
    log_safe._RATE.clear()
    for _ in range(12):
        log_safe.log_swallowed("site_a", ValueError("x"), file="f.py")
    log_safe.log_swallowed("site_b", None)
    sites = [kw["site"] for _, kw in sent]
    assert sites.count("site_a") == 5 and sites.count("site_b") == 1
    assert sent[0][0] == "swallowed_exception" and sent[0][1]["exc_type"] == "ValueError"
    assert sent[0][1]["file"] == "f.py"
