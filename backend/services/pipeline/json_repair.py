"""services.pipeline.json_repair: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

import ast
import json
import re
from .common import (
    _dlog,
)

# ---------------------------------------------------------------------------
# Helper: _extract_json_from_text
# ---------------------------------------------------------------------------

def _extract_json_from_text(text: str) -> dict:
    """
    Extract and parse JSON from Claude's response text.

    Tries:
    1. Direct parse
    2. Slice from first '{' to last '}'
    3. ```json ... ``` fenced block
    """
    stripped = text.strip()

    # 1. Direct parse
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    # 2. First '{' to last '}'
    first_brace = stripped.find("{")
    last_brace = stripped.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        try:
            return json.loads(stripped[first_brace : last_brace + 1])
        except json.JSONDecodeError:
            pass

    # 3. ```json ... ``` fenced block
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, re.DOTALL)
    if fence_match:
        try:
            return json.loads(fence_match.group(1))
        except json.JSONDecodeError:
            pass

    raise ValueError(f"Could not parse JSON from response: {text[:300]}")


def _extract_json_from_text(text: str) -> str:
    """
    Robustly extract a JSON object from a string that may have:
    - Markdown code fences (```json ... ```)
    - Preamble text before the JSON
    - Trailing explanation after the JSON
    Returns the raw JSON string, or the original text if no {} found.
    """
    if not text:
        return text
    # Strip markdown fences first
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.split("\n")
        # Drop first line (```json or ```) and last line if it's a closing fence
        inner_lines = lines[1:]
        if inner_lines and inner_lines[-1].strip() == "```":
            inner_lines = inner_lines[:-1]
        stripped = "\n".join(inner_lines).strip()
    # Find the outermost { ... } block
    start = stripped.find("{")
    if start == -1:
        return stripped  # Let json.loads fail naturally with a clear error
    # Find matching closing brace.
    # Bug fix (proven session 97b7046f): a naive counter treats every "{"/"}"
    # as structural, even ones that appear INSIDE quoted JSON string values
    # (e.g. QA prose describing broken code: "...stray '</span></div>))}'
    # fragment..." or "...'{ label: \"Virtual scrolling\", ... }'...").
    # That closes the object dozens/hundreds of chars early, produces an
    # unparseable fragment, and the caller mislabels a COMPLETE, valid
    # response as "truncated by max_tokens" (stop_reason was actually
    # end_turn — verified against raw model response in that session).
    # Track whether we're inside a JSON string (honoring backslash escapes)
    # so braces inside string values never affect nesting depth.
    depth = 0
    end = -1
    in_string = False
    escape = False
    for i, ch in enumerate(stripped[start:], start=start):
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i
                break
    if end == -1:
        return stripped[start:]  # Best effort: return from first { to end
    extracted = stripped[start:end + 1]
    # Fast path: already valid JSON
    try:
        json.loads(extracted)
        return extracted
    except json.JSONDecodeError:
        pass
    # Fallback: handle Python-style dicts (single-quoted keys/values, unquoted keys)
    # ast.literal_eval handles {'key': 'val'} which json.loads rejects
    try:
        obj = ast.literal_eval(extracted)
        return json.dumps(obj)
    except Exception:
        pass
    return extracted  # Return as-is and let caller surface the error


def _extract_json_with_keys(text: str, required: tuple) -> str:
    """Return the last JSON object in ``text`` that has every key in ``required``.

    Reviews often quote code such as ``.catch(() => {})`` in prose before the
    verdict, so the first ``{`` is not necessarily the answer. Every ``{`` is
    tried with ``raw_decode``. When no object qualifies, this falls back to
    ``_extract_json_from_text`` so callers keep their existing error handling.
    """
    if not text:
        return text
    decoder = json.JSONDecoder()
    found = None
    start = text.find("{")
    while start != -1:
        try:
            obj, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            obj, end = None, start + 1
        if isinstance(obj, dict) and all(k in obj for k in required):
            found = obj
        else:
            end = start + 1
        start = text.find("{", end)
    if found is not None:
        return json.dumps(found)
    return _extract_json_from_text(text)


def _salvage_fields_from_truncated_json(raw_text: str) -> dict:
    """
    Best-effort field recovery for a QA response that WAS valid JSON but got
    cut off mid-object by max_tokens (e.g. a 'thinking'-heavy model burns most
    of its budget reasoning, then the JSON text itself is truncated partway
    through a later field). json.loads() rejects the whole object in that
    case, but earlier fields (verdict, qa_score, summary, and any fully-quoted
    array items) are often complete and worth keeping instead of discarding.

    Root cause proven in session 0183c92e-30a2-4a92-9478-fecfe9769e03: the
    response was cut off mid-string inside "plan_deviation", after "verdict",
    "qa_score", "summary", "import_issues", "downstream_risks", and
    "type_errors" had already been written in full.
    """
    import re
    salvaged: dict = {}

    m = re.search(r'"verdict"\s*:\s*"(blocked|safe|warning)"', raw_text)
    if m:
        salvaged["verdict"] = m.group(1)

    m = re.search(r'"qa_score"\s*:\s*(\d{1,2})', raw_text)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 10:
            salvaged["qa_score"] = val

    for field in ("summary", "plan_deviation"):
        m = re.search(rf'"{field}"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
        if m:
            # Unescape via json.loads (not str.encode/decode('unicode_escape'),
            # which mis-decodes real UTF-8 multibyte chars like em-dashes —
            # the raw text here is already a proper unicode str, so only
            # JSON's own escape grammar (\", \\, \n, \uXXXX, ...) needs undoing).
            try:
                salvaged[field] = json.loads(f'"{m.group(1)}"')
            except json.JSONDecodeError:
                salvaged[field] = m.group(1)

    # Array-of-strings fields: grab whichever complete quoted strings sit
    # inside the array, even if the array (or the whole object) never closed.
    _array_fields = ("import_issues", "downstream_risks", "type_errors", "logic_errors")
    for field in _array_fields:
        m = re.search(rf'"{field}"\s*:\s*\[(.*?)(?:\]|"(?:{"|".join(_array_fields + ("summary", "plan_deviation"))})"\s*:|$)', raw_text, re.DOTALL)
        if m:
            _raw_items = re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1))
            items = []
            for _it in _raw_items:
                try:
                    items.append(json.loads(f'"{_it}"'))
                except json.JSONDecodeError:
                    items.append(_it)
            if items:
                salvaged[field] = items

    return salvaged


def _json_unescape_string(s: str) -> str:
    """
    Unescape JSON string escape sequences (\\n, \\t, \\r, \\", \\\\, \\/, \\b,
    \\f, \\uXXXX) in text extracted via regex from a JSON-style field value.

    Root cause this fixes: _regex_extract_edit_block's JSON-style branch grabs
    raw text between quotes without ever unescaping it. When a model (any
    model, not just GPT) emits a well-formed JSON string containing "\\n" for
    a real newline, that literal 2-character sequence was being written
    verbatim into the target file instead of a real newline byte, producing
    invalid/corrupted code that QA correctly flagged (proven byte-for-byte
    against a real production payload, session d8f0ed39, 2026-07-24).
    """
    out = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == '\\' and i + 1 < n:
            nxt = s[i + 1]
            mapping = {'n': '\n', 't': '\t', 'r': '\r', '"': '"',
                       '\\': '\\', '/': '/', 'b': '\b', 'f': '\f'}
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
            if nxt == 'u' and i + 5 < n:
                hexs = s[i + 2:i + 6]
                try:
                    out.append(chr(int(hexs, 16)))
                    i += 6
                    continue
                except ValueError:
                    pass
            out.append(ch)
            i += 1
        else:
            out.append(ch)
            i += 1
    return ''.join(out)


def _regex_extract_edit_block(raw: str) -> dict | None:
    """
    Regex-based fallback for extracting edit block fields when JSON parsing
    fails due to unescaped quotes (className="...") or literal newlines in
    code content.

    Handles two formats Claude produces:
      1. JSON-style:  "field": "...code..."  (with unescaped internal quotes)
      2. Hybrid XML:  "field">...code...</field>

    Returns a dict with at least 'filename' and 'new_code', or None if
    extraction fails.
    """
    _dlog("regex_extract_invoked", raw_len=len(raw))
    result = {}
    # file_level_anchor/file_level_insert added (session 93f5cff6, all models):
    # this fallback previously only knew about the old_code/new_code channel,
    # so a truncated response using the file_level_anchor/file_level_insert
    # channel (needed for append-only edits outside the target symbol) fell
    # through every parser with nothing recovered.
    KNOWN_KEYS = ("filename", "symbol", "description", "old_code", "new_code",
                  "edit_start_line", "edit_end_line",
                  "file_level_anchor", "file_level_insert", "add_imports")

    # ── Find all field key positions to establish boundaries ──
    key_positions = []
    for key in KNOWN_KEYS:
        for m in re.finditer(rf'"{key}"\s*', raw):
            key_positions.append((m.start(), key, m.end()))
    key_positions.sort(key=lambda x: x[0])

    # ── Simple string fields ──
    for field in ("filename", "symbol", "description"):
        m = re.search(rf'"{field}"\s*:\s*"([^"]*)"', raw)
        if m:
            result[field] = m.group(1)
        else:
            # Pure XML fallback: <field>value</field>
            m_xml = re.search(rf'<{field}>(.*?)</{field}>', raw)
            if m_xml:
                result[field] = m_xml.group(1).strip()

    # ── Integer fields ──
    for field in ("edit_start_line", "edit_end_line"):
        m = re.search(rf'"{field}"\s*:\s*(\d+)', raw)
        if m:
            result[field] = int(m.group(1))
        else:
            # Pure XML fallback: <field>123</field>
            m_xml = re.search(rf'<{field}>(\d+)</{field}>', raw)
            if m_xml:
                result[field] = int(m_xml.group(1))

    # ── Code fields ──
    # file_level_anchor/file_level_insert use the SAME quoted-string-with-code
    # shape as old_code/new_code, so they share this exact extraction logic
    # (session 93f5cff6, all models — see KNOWN_KEYS comment above).
    for field in ("old_code", "new_code", "file_level_anchor", "file_level_insert",
                  "add_imports"):
        # Try hybrid XML first: "field">...code...</field>
        m_xml = re.search(rf'"{field}"[^>]*>(.*?)</{field}>', raw, re.DOTALL)
        if m_xml:
            result[field] = m_xml.group(1).strip("\n")
            continue

        # Pure XML fallback: <field>...code...</field>
        m_pure_xml = re.search(rf'<{field}>\n?(.*?)\n?</{field}>', raw, re.DOTALL)
        if m_pure_xml:
            result[field] = m_pure_xml.group(1).strip("\n")
            continue

        # JSON-style: "field": "...code..."
        m_json = re.search(rf'"{field}"\s*:\s*"', raw)
        if not m_json:
            continue

        code_start = m_json.end()

        # Find next key boundary after this field
        next_boundary = len(raw)
        for pos, kname, _ in key_positions:
            if pos > m_json.start() and kname != field:
                next_boundary = pos
                break

        segment = raw[code_start:next_boundary]

        # Strip from the end in phases:
        # Phase 1: Remove trailing whitespace-only and JSON-structural lines
        #          (}, ]) — these are OUTSIDE the string value
        # Phase 2: Remove the closing quote line (" or ",) — ends the string
        # Phase 3: STOP — everything above is code (even } on its own line)
        lines = segment.split('\n')

        # Phase 1
        while lines:
            s = lines[-1].strip()
            if s in ('', '}', ']', '},', '],', ',', ';'):
                lines.pop()
            else:
                break

        # Phase 2
        if lines:
            s = lines[-1].strip()
            if s in ('"', '",'):
                lines.pop()
            else:
                # Single-line case: closing "} or ", or "; stuck to code
                # (";  observed from malformed model output that appends a
                #  stray semicolon after the closing quote — see
                #  regex_extract_invoked _dlog trace, session d8f0ed39)
                last = lines[-1]
                if last.endswith('";'):
                    lines[-1] = last[:-2]
                elif last.endswith('"}') or last.endswith('",'):
                    lines[-1] = last[:-2]
                elif last.endswith('"'):
                    lines[-1] = last[:-1]

        code = '\n'.join(lines).strip('\n')
        if code:
            unescaped = _json_unescape_string(code)
            if unescaped != code:
                _dlog("regex_extract_json_unescaped", field=field,
                      before_len=len(code), after_len=len(unescaped),
                      had_literal_backslash_n=('\\n' in code))
            result[field] = unescaped

    if result.get("filename") and (
        result.get("new_code")
        or (result.get("file_level_anchor") and result.get("file_level_insert"))
    ):
        # Tag which extraction formats were used for debugging
        _json_keys_found = len(key_positions)
        _xml_tags_used = any(
            re.search(rf'<{f}>', raw) for f in KNOWN_KEYS
            if f in result and not any(k == f for _, k, _ in key_positions)
        )
        result["_extraction_format"] = (
            "pure_xml" if _xml_tags_used and _json_keys_found == 0
            else "hybrid" if _xml_tags_used
            else "json_regex"
        )
        _dlog("regex_extract_success", filename=result.get("filename"),
              extraction_format=result["_extraction_format"],
              has_old_code=bool(result.get("old_code")),
              new_code_len=len(result.get("new_code", "")))
        return result
    _dlog("regex_extract_failed", raw_len=len(raw),
          has_filename=bool(result.get("filename")),
          has_new_code=bool(result.get("new_code")))
    return None


def _repair_json(text: str) -> str:
    """
    Repair common JSON issues from LLM output.
    The most frequent failure: Claude writes a large string value (e.g. chat_response
    containing full markdown) with LITERAL newline/tab/carriage-return characters
    inside the JSON string — which is invalid per RFC 8259.
    This function escapes those control characters so json.loads() can succeed.
    """
    result = []
    in_string = False
    escape_next = False
    for ch in text:
        if escape_next:
            result.append(ch)
            escape_next = False
        elif ch == '\\':
            result.append(ch)
            escape_next = True
        elif ch == '"':
            in_string = not in_string
            result.append(ch)
        elif in_string and ch == '\n':
            result.append('\\n')
        elif in_string and ch == '\r':
            result.append('\\r')
        elif in_string and ch == '\t':
            result.append('\\t')
        else:
            result.append(ch)
    return ''.join(result)


def _build_architect_checkpoint_resolved(edit_blocks_raw: list, new_file_blocks_raw: list) -> list:
    """
    Parse raw <edit>/<new_file> tag bodies collected so far in the architect
    turn loop into the same {filename, symbol, description, new_code} shape
    the resolution-phase disconnect checkpoint (session e4e9d098) already
    uses — so chat.py's existing recovery path in the SSE stream's finally
    block can reconstruct them with zero changes on that side.

    Pure and defensive by design: called every turn a disconnect could hit,
    on data that may include an in-flight, not-yet-closed block or LLM JSON
    with minor formatting slips. A block that can't be parsed (even after
    _repair_json) is silently skipped — recovering the OTHER, valid blocks
    is strictly better than losing the checkpoint attempt to one bad block,
    and this must never raise into the caller's streaming loop.
    """
    resolved: list = []
    for _raw in edit_blocks_raw:
        try:
            _rd = json.loads(_raw.strip())
        except Exception:
            try:
                _rd = json.loads(_repair_json(_raw.strip()))
            except Exception:
                continue
        if not isinstance(_rd, dict):
            continue
        resolved.append({
            "filename": _rd.get("filename", "?"),
            "symbol": _rd.get("symbol", "?"),
            "description": _rd.get("description", ""),
            "new_code": _rd.get("new_code", ""),
        })
    for _raw in new_file_blocks_raw:
        try:
            _rd = json.loads(_raw.strip())
        except Exception:
            try:
                _rd = json.loads(_repair_json(_raw.strip()))
            except Exception:
                continue
        if not isinstance(_rd, dict):
            continue
        resolved.append({
            "filename": _rd.get("filename", "?"),
            "symbol": "(new file)",
            "description": _rd.get("description", ""),
            "new_code": _rd.get("content", ""),
        })
    return resolved


def normalize_plan_new_file(raw: str, filename: str) -> str:
    """Save a plan create step under the step's filename.

    The model often wraps the file as JSON, and sometimes nests that JSON
    again as the content string. The step name wins over any name inside
    the body, including a name guessed from the plan text.
    """
    import json as _json

    text = (raw or "").strip()
    data = None
    try:
        data = _json.loads(text)
    except Exception:
        try:
            data = _json.loads(_repair_json(text))
        except Exception:
            data = None
    content = text
    language = ""
    summary = ""
    if isinstance(data, dict):
        inner = data.get("content")
        content = inner if isinstance(inner, str) and inner.strip() else text
        language = str(data.get("language") or "")
        summary = str(data.get("summary") or "")
    elif isinstance(data, str) and data.strip():
        content = data
    nested = content.strip()
    if nested.startswith("{") and '"content"' in nested[:400]:
        try:
            again = _json.loads(nested)
        except Exception:
            again = None
        if isinstance(again, dict) and isinstance(again.get("content"), str) and again["content"].strip():
            content = again["content"]
            language = language or str(again.get("language") or "")
            summary = summary or str(again.get("summary") or "")
    return _json.dumps({
        "filename": filename,
        "content": content,
        "language": language,
        "summary": summary,
    })


def _infer_new_file_from_raw(raw_content: str, user_request: str) -> dict | None:
    """
    Fallback for GPT models that write raw file content inside <new_file>
    tags without the required JSON wrapper {"filename", "content", ...}.

    Attempts to infer the filename from:
      1. A header line in the raw content (e.g. "// filename: foo.tsx")
      2. File extensions / paths mentioned in the user's request
      3. Content signature detection (<!DOCTYPE → .html, import React → .tsx, etc.)

    Returns {"filename", "content", "language", "summary"} or None if
    the raw content doesn't look like actual file content.
    """
    if not raw_content or len(raw_content) < 20:
        return None

    lines = raw_content.split("\n", 5)
    first_line = lines[0].strip() if lines else ""

    # ── 1. Header-line filename (model wrote "// filename: X" or "filename: X") ──
    import re as _re_inf
    _header_pat = _re_inf.match(
        r'^(?://|#|/\*|<!--)?\s*(?:file(?:name)?|path)\s*[:=]\s*["\']?(.+?)["\']?\s*(?:\*/|-->)?$',
        first_line, _re_inf.IGNORECASE,
    )
    if _header_pat:
        inferred_name = _header_pat.group(1).strip()
        content = "\n".join(lines[1:]) if len(lines) > 1 else raw_content
    else:
        inferred_name = None
        content = raw_content

    # ── 2. Filename from user request ──
    if not inferred_name:
        _file_pat = _re_inf.findall(
            r'[\w./-]+\.(?:html|htm|tsx|jsx|ts|js|py|css|scss|json|md|go|rs|vue|svelte|yaml|yml|toml|sh)',
            user_request,
        )
        if _file_pat:
            inferred_name = _file_pat[0]

    # ── 3. Content signature detection ──
    _sig_map = [
        (r'^\s*<!DOCTYPE\s+html|^\s*<html', 'index.html', 'html'),
        (r'^\s*import\s+React|^\s*"use client"', 'Component.tsx', 'typescript'),
        (r'^\s*from\s+\w+\s+import|^\s*import\s+\w+|^\s*def\s+\w+|^\s*class\s+\w+', 'module.py', 'python'),
        (r'^\s*package\s+main', 'main.go', 'go'),
        (r'^\s*fn\s+main|^\s*use\s+std', 'main.rs', 'rust'),
        (r'^\s*<template>|^\s*<script\s+setup', 'Component.vue', 'vue'),
        (r'^\s*\{', 'data.json', 'json'),
    ]
    detected_lang = ""
    for _pat, _default_name, _lang in _sig_map:
        if _re_inf.search(_pat, raw_content[:500], _re_inf.MULTILINE | _re_inf.IGNORECASE):
            if not inferred_name:
                inferred_name = _default_name
            detected_lang = _lang
            break

    if not inferred_name:
        # Last resort: can't determine filename, don't guess blindly
        return None

    return {
        "filename": inferred_name,
        "content": content.strip(),
        "language": detected_lang,
        "summary": f"New file (recovered from raw model output)",
    }
