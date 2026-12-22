"""Translate focused edits into the resolver's original symbol coordinate space."""
import ast
import re


def _target(smap, name):
    matches = [s for s in smap.symbols if name in (s.name, s.full_path)]
    if len(matches) != 1:
        raise ValueError(f'Cannot uniquely locate {name} after earlier edits; retry with an exact target.')
    return matches[0]


def resolver_block(block, filename, before, running, baseline, refreshed):
    # The running splice needs the unmodified coordinates. Only the resolver,
    # which builds independent replacements against original symbols, gets this copy.
    if not before or before == running or not block.get('edit_start_line') or not block.get('edit_end_line'):
        return block
    if block.get('filename') != filename or not baseline or not refreshed or refreshed is baseline:
        raise ValueError('Missing refreshed file identity for a chained line edit.')
    name = block.get('symbol')
    old, now = _target(baseline, name), _target(refreshed, name)
    if old.full_path != now.full_path or old.symbol_type != now.symbol_type:
        raise ValueError(f'Target changed during chained edit: {name}.')
    a, b = int(block['edit_start_line']), int(block['edit_end_line'])
    if not now.start_line <= a <= b <= now.end_line:
        raise ValueError(f'Chained range outside current {name}; retry with exact source lines.')
    offset = now.start_line - old.start_line
    if not offset:
        return block
    if old.code != now.code:
        raise ValueError(f'{name} moved and changed; retry against the saved file.')
    if not old.start_line <= a-offset <= b-offset <= old.end_line or (
            before.splitlines(keepends=True)[a-offset-1:b-offset] != running.splitlines(keepends=True)[a-1:b]):
        raise ValueError(f'Cannot verify the shifted source span for {name}.')
    return dict(block, edit_start_line=a-offset, edit_end_line=b-offset)


def check_draft(block, content, description):
    """Preview the running splice, not the translated resolver copy."""
    from services.pipeline.snippet_apply import _plan_chain_splice_method
    old, new = block.get('old_code'), block.get('new_code')
    if not isinstance(new, str):
        return
    preview = None
    if block.get('edit_start_line') and block.get('edit_end_line'):
        start, end = int(block['edit_start_line']) - 1, int(block['edit_end_line'])
        lines = content.splitlines(keepends=True)
        if (0 <= start < end <= len(lines) and
                _plan_chain_splice_method(end-start, new, old, content,
                                          old_block=''.join(lines[start:end])) == 'line_splice'):
            replacement = new + ('\n' if new and not new.endswith('\n') else '')
            preview = ''.join(lines[:start]) + replacement + ''.join(lines[end:])
    if preview is None and old and old in content:
        preview = content.replace(old, new, 1)
    if preview is not None:
        loss = schema_loss(content, preview, description)
        if loss:
            raise ValueError(loss)


def schema_loss(before, after, description):
    """Guard unrelated SQLite columns in broad replacements, without running SQL."""
    if not before or '_init_sqlite' not in before or 'create table' not in before.lower():
        return ''
    from services.build_contracts import _schema
    try:
        old, _ = _schema(ast.parse(before))
        new, added = _schema(ast.parse(after))
    except (SyntaxError, ValueError):
        return ''  # syntax verification owns these diagnostics
    for table, cols in old.items():
        for col in sorted(cols - new.get(table, set())):
            if col in {'foreign', 'constraint', 'unique', 'check', 'primary'} or (table, col) in added:
                continue
            if re.search(r'\b(?:drop|remove|rename|delete)\b[^.\n]{0,100}\b' + re.escape(col) + r'\b', description, re.I):
                continue
            return f'Unrequested SQLite schema loss: {table}.{col}. Preserve existing columns in the replacement.'
    return ''
