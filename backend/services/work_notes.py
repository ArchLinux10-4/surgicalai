"""Display hints for public assistant text. Never parse tool arguments or thinking."""

import re

from services.live_prose import LiveProse


GUIDANCE = """
For substantial work, before your first lookup or command write one public line: Update: [goal and concrete first check]. Later, only share a new finding, changed approach, blocker or verification step and what comes next. Be specific, in the user's language, under 220 characters. No private reasoning, secrets, filler, repetition or unverified claims. Follow the line immediately with the actual tool request in the SAME response. Never send an update alone or inside tool arguments. Skip for direct answers, edits, plans and other strict output formats themselves."""


def public_note(text, *, tagged=False):
    """Opt-in, single public line at the start of a dispatched tool round.

    Tag loops pass the entire assistant round; read only up to the first tag.
    Native loops pass public content, never reasoning deltas or call JSON.
    No marker, extra prose, oversized line or suspect data: no annotation.
    """
    if not isinstance(text, str):
        return None
    head = text[:256].lstrip()
    if not head.startswith('Update: '):
        return None
    if tagged:
        head, sep, _ = head.partition('<')
        if not sep or not head.endswith(('\n', '\r')):
            return None
    elif len(text) > 255:
        return None
    note = head[8:].strip(' \t\r\n')
    if not 1 <= len(note) <= 220 or re.search(
            r'[<>`{}\x00-\x1f\x7f\u2028-\u202e\u2066-\u2069]|://|\]\(', note):
        return None
    from services.tool_activity import redact
    return note if redact(note) == note else None


class NoteAwareProse(LiveProse):
    """Keep a possible tool introduction out of Ask/Plan's durable answer.

    Ordinary prose streams immediately. Buffer at most one short marker line;
    the existing end-of-round fallback emits direct answers in full. Only an
    actual annotated request consumes the line as activity instead of prose.
    """
    pending = ''

    def feed(self, delta):
        if self.emitted:
            return super().feed(delta)
        candidate = self.pending + delta
        value = candidate.lstrip()
        if len(candidate) <= 255 and ('Update: '.startswith(value) or (
                value.startswith('Update: ') and '\n' not in value.rstrip() and '\r' not in value.rstrip())):
            self.pending = candidate
            return ''
        self.pending = ''
        return super().feed(candidate)


def task_result(text, rows):
    """Keep the limited task summary for the result, not tool introductions.

    Preserve the transcript separately. Only skip exact leading lines backed by
    matching tool starts, never arbitrary prose, code, or a partial last line.
    """
    body = text
    for row in rows or ():
        note = row.get('public_update')
        if not row.get('in_reply') or not isinstance(note, str) or not note:
            continue
        line, _, rest = body.partition('\n')
        if line.strip() != 'Update: ' + note:
            break
        body = rest.lstrip('\r\n')
    return body if body.strip() else text


class BackgroundNotes:
    """Polling tasks have no live client. Retain only annotated activity, never output."""

    def __init__(self, task_id):
        from services.tool_activity import ToolTrail
        self.task_id = task_id
        self.trail = ToolTrail()

    def observe(self, event):
        # Only the starts that carry an introduction need a history row.
        if event.get('phase') == 'start' and not event.get('public_update'):
            return
        safe = {k: event[k] for k in ('type', 'id', 'phase', 'kind', 'label', 'done_label',
                                       'status', 'ok', 'ms', 'public_update', 'in_reply') if k in event}
        self.trail.observe({**safe, 'task_id': self.task_id})

    def rows(self):
        return self.trail.rows() or None
