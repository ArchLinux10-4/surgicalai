"""Read-only Build checks on the composed Python overlay. Never import project code.

These are positive-evidence checks, not a Python environment or a SQL interpreter:
check local module paths and direct SQL against this project's _init_sqlite pattern.
Do not infer package exports, installed dependencies or dynamic SQL.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re


def _guarded(node):
    if isinstance(node, ast.If):
        return ast.unparse(node.test) in ('TYPE_CHECKING', 'typing.TYPE_CHECKING', 'False')
    return isinstance(node, ast.Try) and any(
        h.type is None or any(isinstance(n, ast.Name) and n.id in
                              {'ImportError', 'ModuleNotFoundError', 'Exception'}
                              for n in ast.walk(h.type)) for h in node.handlers
    )


def _imports(tree):
    # An optional dependency or a typing-only import isn't a runtime prerequisite.
    optional = set()
    for node in ast.walk(tree):
        if _guarded(node):
            optional.update(n for stmt in node.body for n in ast.walk(stmt))
    for node in ast.walk(tree):
        if node in optional:
            continue
        if isinstance(node, ast.ImportFrom) and node.module:
            yield '.' * node.level + node.module, node
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node


def _missing(module, filename, overlay, local):
    parts = module.lstrip('.').split('.')
    level = len(module) - len(module.lstrip('.'))
    roots = filename.parents
    if level:
        roots = roots[level - 1:level]
    elif len(parts) == 1:
        return False  # Can't distinguish an absent top-level module from a dependency.
    else:
        roots = [r for r in roots if local(r / parts[0]).is_dir() or any(
            r / parts[0] in p.parents for p in overlay)]
        if not roots:
            return False
    for root in roots:
        path = root.joinpath(*parts)
        if local(path).is_dir() or any(path in p.parents for p in overlay):
            return False
        if any(p in overlay or local(p).is_file() for p in
               (path.with_suffix('.py'), path.with_suffix('.pyi'))):
            return False
    return True


def _arguments(tree):
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ('execute', 'executemany') and node.args):
            yield node.args[0]


def _sql(tree):
    for arg in _arguments(tree):
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            yield ' '.join(arg.value.lower().split()), arg


def _schema(tree):
    created, added = {}, set()
    for init in tree.body:
        if not isinstance(init, ast.FunctionDef) or init.name != '_init_sqlite':
            continue
        for sql, _ in _sql(init):
            create = re.match(r'create table (?:if not exists )?(\w+)\s*\((.*)\)', sql)
            if create:
                created[create[1]] = set(re.findall(r'(?:^|,)\s*["`\[]?(\w+)', create[2]))
            alter = re.match(r'alter table (\w+) add (?:column )?["`\[]?(\w+)', sql)
            if alter:
                added.add((alter[1], alter[2]))
        # This project also migrates columns via a literal list and one f-string.
        for loop in ast.walk(init):
            if not (isinstance(loop, ast.For) and isinstance(loop.target, ast.Name)
                    and isinstance(loop.iter, (ast.Tuple, ast.List))):
                continue
            for arg in _arguments(loop):
                if not isinstance(arg, ast.JoinedStr) or len(arg.values) < 2:
                    continue
                prefix, field = arg.values[:2]
                if (isinstance(prefix, ast.Constant) and isinstance(field, ast.FormattedValue)
                        and isinstance(field.value, ast.Name) and field.value.id == loop.target.id):
                    match = re.fullmatch(r'alter table (\w+) add column ', prefix.value.lower())
                    if match:
                        added.update((match[1], n.value.lower()) for n in loop.iter.elts
                                     if isinstance(n, ast.Constant) and isinstance(n.value, str))
    return created, added


def _uses(tree):
    for sql, arg in _sql(tree):
        insert = re.match(r'insert (?:or \w+ )?into (\w+)\s*\(([^()]*)\)', sql)
        update = re.match(r'update (\w+) set (.*)', sql)
        select = re.match(r'select ([\w, *]+?) from (\w+)(?: where |;?$| order | limit )', sql)
        if insert:
            table, columns = insert[1], insert[2].split(',')
        elif update:
            table = update[1]
            columns = re.findall(r'(?:^|,)\s*(\w+)\s*=', update[2].partition(' where ')[0])
        elif select and ' join ' not in sql:
            table, columns = select[2], select[1].split(',')
        else:
            continue
        if not insert and 'select ' not in sql[7:] and ' join ' not in sql:
            where = re.sub(r"'(?:[^']|'')*'", '?', sql.partition(' where ')[2])
            columns.extend(re.findall(r'(?:^| and | or )(\w+)\s*=', where))
        for col in columns:
            name = col.strip().strip('"`[]')
            if re.fullmatch(r'[a-z_]\w*', name) and name not in {
                'null', 'true', 'false', 'rowid', '_rowid_', 'oid',
                'current_timestamp', 'current_time', 'current_date',
            }:
                yield (table, name), arg


def check_contracts(root: str, candidates: dict[str, str], *,
                    originals: dict[str, str | None] | None = None) -> list[str]:
    """Report new requirements against disk, or the supplied pre-save Python files."""
    base = Path(root).resolve(strict=True)
    overlay = {Path(k): v for k, v in candidates.items() if k.endswith('.py')}
    baseline = {Path(k): v for k, v in (originals or {}).items() if k.endswith('.py')}
    if originals is not None and (baseline.keys() != overlay.keys() or any(
            value is not None and not isinstance(value, str) for value in baseline.values())):
        raise RuntimeError('Incomplete Python Build baseline')

    def local(path):
        resolved = (base / path).resolve()
        if not resolved.is_relative_to(base):
            raise ValueError(f'Outside project: {path}')
        return resolved

    def original(path):
        file = local(path)
        if path in baseline:
            return ast.parse(baseline[path] or '', str(path))
        return ast.parse(file.read_bytes() if file.is_file() else '', str(path))

    errors = []
    schemas = {}
    for path, text in overlay.items():
        try:
            tree = ast.parse(text, str(path))
        except SyntaxError as exc:
            errors.append(f'{path}:{exc.lineno or 1}:{exc.offset or 1} Python: {exc.msg}')
            continue
        try:
            old = original(path)
        except SyntaxError:
            old = ast.parse('')  # Permit repairing a broken original.
        imports = dict(_imports(old))
        for module, node in _imports(tree):
            if module not in imports and _missing(module, path, overlay, local):
                errors.append(f'{path}:{node.lineno}:{node.col_offset + 1} '
                              f'Missing local module {module}; include it or fix the import.')
                imports[module] = node

        prior = dict(_uses(old))
        uses = {}
        for key, node in _uses(tree):
            if key not in prior and (key not in uses or node.lineno < uses[key].lineno):
                uses[key] = node
        if not uses:
            continue
        db = next((p / 'database.py' for p in path.parents
                   if p / 'database.py' in overlay or local(p / 'database.py').is_file()), None)
        if db is None:
            continue
        if db not in schemas:
            try:
                before = _schema(original(db))
                after = _schema(ast.parse(overlay[db])) if db in overlay else before
            except SyntaxError:
                if db in overlay:
                    continue  # Candidate syntax is reported at its own coordinates.
                raise
            schemas[db] = before, after
        (existing, _), (created, added) = schemas[db]
        for (table, col), node in uses.items():
            if table not in created or (table, col) in added:
                continue
            if col not in created[table]:
                need = 'fresh schema and upgrade migration' if table in existing else 'fresh schema'
            elif table in existing and col not in existing[table]:
                need = 'upgrade migration'
            else:
                continue
            errors.append(f'{path}:{node.lineno}:{node.col_offset + 1} SQLite {table}.{col}: '
                          f'missing {need} in {db}; check _init_sqlite and ALTER TABLE ADD COLUMN.')
    return sorted(errors)
