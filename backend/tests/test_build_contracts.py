"""Final-overlay checks only; fixtures are text and are never imported."""
import sqlite3

import pytest

from services.build_contracts import check_contracts


DB = 'backend/database.py'
CHAT = 'backend/routers/chat.py'
HELPER = 'backend/services/chat_titles.py'
CREATE = 'CREATE TABLE IF NOT EXISTS chat_sessions (id TEXT PRIMARY KEY, title TEXT)'
COLUMN = 'auto_title_pending INTEGER NOT NULL DEFAULT 0'
ALTER = 'ALTER TABLE chat_sessions ADD COLUMN ' + COLUMN
INSERT = 'INSERT INTO chat_sessions (id, title, auto_title_pending) VALUES (?, ?, ?)'
ROUTE = f'''def stream():
    from services.chat_titles import title_from_prompt
    conn.execute({INSERT!r}, values)
    conn.execute("UPDATE chat_sessions SET title = ?, auto_title_pending = 0 WHERE id = ?")
'''


def database(create=CREATE, alter=''):
    return f'''raise RuntimeError('never import this file')
def _init_sqlite():
    cur.execute({create!r})
    if 'auto_title_pending' not in existing_cols:
        cur.execute({alter!r})
def _init_postgres():
    cur.execute({ALTER!r})
'''


@pytest.fixture
def project(tmp_path):
    (tmp_path / HELPER).parent.mkdir(parents=True)
    (tmp_path / CHAT).parent.mkdir()
    (tmp_path / CHAT).write_text('from services.legacy import x\n')
    (tmp_path / DB).write_text(database())
    return tmp_path


def test_final_subset_rechecks_after_qa_removes_companions(project):
    candidates = {CHAT: ROUTE, HELPER: 'raise RuntimeError()', DB: database(alter=ALTER)}
    assert check_contracts(str(project), candidates) == []
    del candidates[HELPER], candidates[DB]
    errors = check_contracts(str(project), candidates)
    assert len(errors) == 2
    assert errors[0].startswith(f'{CHAT}:2:5 ') and 'services.chat_titles' in errors[0]
    assert errors[1].startswith(f'{CHAT}:3:18 ') and 'chat_sessions.auto_title_pending' in errors[1]
    assert 'fresh' in errors[1] and 'upgrade' in errors[1]
    assert not (project / HELPER).exists()
    assert (project / DB).read_text() == database()


@pytest.mark.parametrize('upgrading', [False, True])
@pytest.mark.parametrize('create_column', [False, True])
def test_create_only_vs_guarded_upgrade(project, upgrading, create_column):
    create = CREATE[:-1] + ', ' + COLUMN + ')' if create_column else CREATE
    candidates = {CHAT: ROUTE, HELPER: '', DB: database(create)}
    error, = check_contracts(str(project), candidates)
    assert 'upgrade' in error and ('fresh' in error) == (not create_column)
    # Independent oracle: run only fixed fixture SQL on a transient SQLite database.
    with sqlite3.connect(':memory:') as conn:
        if upgrading:
            conn.execute(CREATE)
            conn.execute("INSERT INTO chat_sessions VALUES ('old', 'Old')")
        conn.execute(create)
        if upgrading or not create_column:
            with pytest.raises(sqlite3.OperationalError, match='auto_title_pending'):
                conn.execute(INSERT, ('new', 'New Chat', 1))
            conn.execute(ALTER)
        conn.execute(INSERT, ('new', 'New Chat', 1))
        if upgrading:
            assert conn.execute("SELECT auto_title_pending FROM chat_sessions WHERE id='old'").fetchone() == (0,)
    candidates[DB] = database(create, ALTER)
    assert not check_contracts(str(project), candidates)


def test_no_guessing_external_optional_or_preexisting_dependencies(project):
    text = '''from services.legacy import x
from some_external.api import thing
from services import package_attribute
if TYPE_CHECKING:
    import services.types_only
try:
    import services.optional
except ImportError:
    pass
conn.execute("SELECT id, title FROM chat_sessions WHERE id = ?")
conn.execute("SELECT widget FROM unrelated")
'''
    assert not check_contracts(str(project), {CHAT: text, 'other.ts': 'not python'})
    (project / HELPER).write_text('raise RuntimeError()')
    assert not check_contracts(str(project), {CHAT: text + 'import services.chat_titles'})


def test_relative_import_and_new_local_package(project):
    text = 'from ..services.chat_titles import title_from_prompt\nimport widgets.missing'
    candidates = {CHAT: text, 'backend/widgets/__init__.py': ''}
    assert len(check_contracts(str(project), candidates)) == 2
    candidates.update({HELPER: '', 'backend/widgets/missing.py': ''})
    assert not check_contracts(str(project), candidates)


@pytest.mark.parametrize('query', [
    'UPDATE chat_sessions SET title = ?, needs_name = 0 WHERE id = ?',
    'SELECT id FROM chat_sessions WHERE id = ? AND needs_name = 1',
    'SELECT needs_name FROM chat_sessions',
])
def test_column_check_not_specific_to_one_name(project, query):
    source = f'conn.execute({query!r})'
    error, = check_contracts(str(project), {CHAT: source})
    assert 'chat_sessions.needs_name' in error
    (project / CHAT).write_text(source)
    assert not check_contracts(str(project), {CHAT: source + '\npass'})


def test_literal_column_loop(project):
    db = database().replace('def _init_postgres():', '''    for col in ('github_owner', 'github_repo'):
        cur.execute(f"ALTER TABLE chat_sessions ADD COLUMN {col} TEXT")
def _init_postgres():''')
    assert not check_contracts(str(project), {
        DB: db, CHAT: 'conn.execute("SELECT github_owner FROM chat_sessions")',
    })


def test_no_outside_reads_and_invalid_overlay(project):
    with pytest.raises(ValueError, match='Outside project'):
        check_contracts(str(project), {'../outside.py': 'pass'})
    error, = check_contracts(str(project), {HELPER: 'def broken('})
    assert error.startswith(f'{HELPER}:1:')
