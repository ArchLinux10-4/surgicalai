"""Sequential Build staging and readback, using local scratch files and SQLite only."""
import pytest

import database
from services import build_receipts as receipts, build_verification as verification
from services.repo_apply import content_sha


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setattr(database, 'USE_POSTGRES', False)
    monkeypatch.setattr(database, 'DB_PATH', str(tmp_path / 'state.db'))
    database.init_db()
    with database.get_db_ctx() as db:
        db.execute("INSERT INTO chat_sessions (id, title, user_id) VALUES ('s', 'Test', 'u')")
        db.commit()

    def store(name, text, base=None):
        with database.get_db_ctx() as db:
            db.execute('INSERT OR REPLACE INTO session_files '
                       '(id, session_id, filename, content, language, repo_path, base_sha) '
                       'VALUES (?, ?, ?, ?, ?, ?, ?)',
                       (name, 's', name, text, 'code', name if base is not None else None,
                        content_sha(base) if base is not None else ''))
            db.commit()
    return store


@pytest.fixture
def repo(tmp_path, monkeypatch, session):
    folder = tmp_path / 'project'
    folder.mkdir()
    data = {'id': 'r', 'root_path': str(folder), 'auto_apply': False}
    monkeypatch.setattr(receipts.repositories, 'repository_for_session', lambda sid: data)
    monkeypatch.setattr(receipts.repositories, '_git', lambda *args: (0, 'main', ''))
    return folder, data, verification.project_identity('s')


def proposal(name, old, new):
    return {'changes_by_file': {name: {'file_id': name, 'changes': [{
        'id': 'edit', 'original_code': old, 'new_code': new,
        'description': 'edit A', 'diff': f'-{old}\n+{new}',
        'symbol': {'name': 'A', 'full_path': 'A', 'symbol_type': 'variable',
                   'start_line': 2, 'end_line': 2, 'code': old},
    }]}}}


def test_upload_full_file_delta_and_exact_readback(session):
    original = 'import sys\nA = 1\nprint(preexisting)\n'
    session('a.py', original)
    with pytest.raises(RuntimeError, match='undefined name'):
        receipts.prepare('s', proposal('a.py', 'A = 1', 'A = missing'), verification.Verification())
    files = receipts.prepare('s', proposal('a.py', 'A = 1', 'A = sys.path'), verification.Verification())
    assert files == {'a.py': (original, original.replace('A = 1', 'A = sys.path'))}
    with pytest.raises(RuntimeError, match='session content'):
        receipts.confirm('s', files, ())  # preparing did not save anything
    session('a.py', files['a.py'][1])
    assert receipts.confirm('s', files, ()) == {'a.py': 'session'}


@pytest.mark.parametrize(('name', 'text'), [('broken.py', 'return 1'), ('x.json', '{'),
                                            ('x.ts', 'const x = ;'), ('x.mjs', 'const x = ;')])
def test_bad_create_never_saved(session, name, text):
    with pytest.raises(RuntimeError, match='Not written'):
        receipts.prepare('s', {'new_files': [{'filename': name, 'content': text}]},
                         verification.Verification())
    assert receipts._row('s', name) is None


def test_stale_source_or_candidate(session):
    session('a.py', 'import sys\nA = 1\n')
    parsed = proposal('a.py', 'A = 1', 'A = 2')
    with pytest.raises(RuntimeError, match='source changed'):
        receipts.prepare('s', parsed, verification.Verification(sources={'a.py': ('a.py', 'old')}))
    with pytest.raises(RuntimeError, match='content changed'):
        receipts.prepare('s', parsed, verification.Verification(candidates={'a.py': 'different'}))


def test_manual_and_auto_apply_readback(session, repo, monkeypatch):
    root, settings, identity = repo
    path = root / 'a.txt'
    path.write_bytes(b'old')
    session('a.txt', 'new\n', 'old')
    files = {'a.txt': ('old', 'new\n')}
    assert receipts.confirm('s', files, identity) == {'a.txt': 'session'}
    settings['auto_apply'] = True
    with pytest.raises(RuntimeError, match='pending'):
        receipts.confirm('s', files, identity)
    path.write_bytes(b'new\r\n')
    settings['auto_apply'] = False
    with pytest.raises(RuntimeError, match='conflict'):
        receipts.confirm('s', files, identity)
    path.write_bytes(b'new\n')
    assert receipts.confirm('s', files, identity) == {'a.txt': 'disk'}
    monkeypatch.setattr(receipts.repositories, '_git', lambda *args: (0, 'different', ''))
    with pytest.raises(RuntimeError, match='branch changed'):
        receipts.confirm('s', files, identity)


def test_combined_python_already_written_still_checked(session, repo):
    root, _, identity = repo
    text = 'from .oops import thing\n'
    (root / 'x.py').write_text(text)
    session('x.py', text, text)
    errors = receipts.final_check('s', {'x.py': ('', text)}, identity)
    assert any('Missing local module .oops' in e for e in errors)


def test_combined_ts_already_written_still_checked(session, repo):
    from services.project_typecheck import _runtime
    root, _, identity = repo
    try:
        _runtime(root)
    except RuntimeError as exc:
        pytest.skip(str(exc))
    (root / 'tsconfig.json').write_text('{"compilerOptions":{"strict":true,"types":[]}}')
    (root / 'consumer.ts').write_text('import { a } from "./a"; const b: number = a;')
    text = 'export const a = "bad";'
    (root / 'a.ts').write_text(text)
    session('a.ts', text, text)
    errors = receipts.final_check('s', {'a.ts': ('export const a = 0;', text)}, identity)
    assert any('consumer.ts' in e and 'TS2322' in e for e in errors)
    assert (root / 'a.ts').read_text() == text


def test_pre_and_post_save_ts_deltas_match_for_new_and_existing_files(tmp_path):
    from services.project_typecheck import check_project, _runtime
    try:
        _runtime(tmp_path)
    except RuntimeError as exc:
        pytest.skip(str(exc))
    (tmp_path / 'tsconfig.json').write_text('{"compilerOptions":{"strict":true,"types":[]}}')
    old = 'export const old: number = "old";'
    (tmp_path / 'a.ts').write_text(old)
    originals = {'a.ts': old, 'new.ts': None}
    candidates = {'a.ts': '\n' + old, 'new.ts': 'export const value: number = "bad";'}
    before = check_project(str(tmp_path), candidates)
    assert len(before) == 1 and before[0].startswith('new.ts:1:')
    for name, text in candidates.items():
        (tmp_path / name).write_text(text)
    assert check_project(str(tmp_path), candidates, originals=originals) == before


def test_manual_python_combined_overlay_and_unavailable_compiler(session, repo, monkeypatch):
    root, _, identity = repo
    original = 'pass\n'
    (root / 'a.py').write_text(original)
    new = 'from .other import value\n'
    session('a.py', new, original)
    session('other.py', 'value = 42', '')
    files = {'a.py': (original, new), 'other.py': (None, 'value = 42')}
    with database.get_db_ctx() as db:
        db.execute("UPDATE session_files SET base_sha = '' WHERE id = 'other.py'")
        db.commit()
    assert receipts.final_check('s', files, identity) == []
    assert not (root / 'other.py').exists()
    assert (root / 'a.py').read_text() == original

    def unavailable(*args, **kwargs):
        raise RuntimeError('Compiler unavailable')

    monkeypatch.setattr('services.project_typecheck.check_project', unavailable)
    (root / 'x.ts').write_text('export {};')
    session('x.ts', 'export {};', 'export {};')
    with pytest.raises(RuntimeError, match='Compiler unavailable'):
        receipts.final_check('s', {'x.ts': (None, 'export {};')}, identity)
