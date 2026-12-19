"""Request-local scheduling and evidence for windowed Edit QA. No file writes."""
import asyncio
from contextlib import asynccontextmanager
import re
import time


_LINE = re.compile(r'\b(?:lines?\s*~?\s*|L)(\d{1,7})(?:\s*[-–]\s*L?(\d{1,7}))?\b', re.I)
_NAME = re.compile(r'[A-Za-z_$][\w$]*')
_CALL = re.compile(r'\s*(?:\?\.)?\s*(?:<[^;()]{1,100}>)?\s*\(')
_DECL = re.compile(r'\b(?:def|function|class|let|const|var|interface|type)\s+$|\b(?:let|const|var)\s+[\[{][^}\]]*$')


def evidence_lines(qa, code, known):
    """Zero-based targets. Convert to numeric refs *before* clustering.

    An identifier mentioned in prose isn't a license to edit every read, prop,
    substring or log message. Keep definitions and exact calls (including
    unchanged callers), and explicit reviewer line ranges. Risk-only prose
    still reaches the correction prompt, not the target set.
    """
    lines = code.splitlines()
    targets, names = set(), set()
    for key in ('summary', 'plan_deviation', 'import_issues', 'type_errors',
                'logic_errors', 'issues', 'downstream_risks', 'risk_verdicts'):
        values = qa.get(key) or []
        for value in values if isinstance(values, list) else [values]:
            text = ' '.join(map(str, value.values())) if isinstance(value, dict) else str(value)
            if key not in ('downstream_risks', 'risk_verdicts'):
                names.update(_NAME.findall(text))
            for start, end in _LINE.findall(text):
                if 1 <= int(start) <= int(end or start) <= len(lines):
                    targets.update(range(int(start) - 1, int(end or start)))
    if known is not None:
        names.intersection_update(known)
    else:
        names = {n for n in names if re.search(r'[a-z][A-Z]|\w_\w', n)}
    for i, line in enumerate(lines):
        if not names or line.lstrip().startswith(('//', '#', '/*', '*')):
            continue
        for token in _NAME.finditer(line):
            if token.group() not in names:
                continue
            before = line[:token.start()]
            if (_DECL.search(before) or _CALL.match(line, token.end())
                    or before.endswith('<') or re.match(r'\s*=(?!=|>)', line[token.end():])):
                targets.add(i)
                break
    return targets


@asynccontextmanager
async def own_tasks(tasks):
    """The streaming caller owns its children even while suspended at yield."""
    owned = tuple(tasks)
    try:
        yield
    finally:
        for task in owned:
            if not task.done():
                task.cancel()
        if owned:
            await asyncio.gather(*owned, return_exceptions=True)


class WindowRejected(ValueError):
    """Invalid model output; retry the same span once, never a partial symbol."""


class HealBudget:
    """Shared across rounds/symbols. Reserve pipeline time for re-review."""
    def __init__(self, seconds=180, calls=12):
        self.until = time.monotonic() + seconds
        self.calls = calls

    def remaining(self, pipeline_left):
        remaining = min(self.until - time.monotonic(), pipeline_left - 30)
        if remaining <= 0:
            raise TimeoutError('Window repair time limit reached')
        return remaining

    def charge(self, pipeline_left):
        self.remaining(pipeline_left)
        if self.calls <= 0:
            raise TimeoutError('Window repair call limit reached')
        self.calls -= 1


def window_progress(change, model, iteration, rounds, index, windows, detail,
                    started, heartbeat=False):
    window = windows[index]
    return dict(type='qa_progress', phase='fixing', change_id=change['change_id'],
                filename=change['filename'], symbol=change['symbol'].name,
                model=model, round=iteration, rounds=max(iteration, rounds),
                window=len(windows) - index, windows=len(windows),
                start_line=window['window_start'] + 1, end_line=window['window_end'] + 1,
                detail=detail, heartbeat=heartbeat,
                elapsed_s=round(time.monotonic() - started, 1))
