from contextlib import contextmanager

import pytest

import database as db
from services import build_journal as journal


IDENTITY = ('project', '/private/root', (0, 'refs/heads/topic'), (0, 'abc'))
FILES = {'a/file': ('', 'changed\n'), 'b/file': (None, 'α?\x00'), 'c': ('old', '')}
HISTORY = [
    {'filename': 'a/file', 'attempt': 1, 'outcome': 'retry', 'reason': 'fix'},
    {'filename': 'a/file', 'attempt': 2, 'outcome': 'passed', 'reason': ''},
    {'phase': 'final_review', 'outcome': 'stopped', 'issues': [{'symbol': 'f'}]},
]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_DIR', tmp_path)
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'state.db')
    monkeypatch.setattr(db, '_dlog', lambda *a, **kw: None)
    db.init_db()
    with db.get_db_ctx() as conn:
        conn.executemany('INSERT INTO chat_sessions (id) VALUES (?)', [('s',), ('other',)])
        conn.commit()


def test_snapshot_survives_restart_and_replaces_in_full():
    assert journal.load('s', 'r', IDENTITY) == ({}, [])
    journal.save('s', 'r', IDENTITY, FILES, HISTORY)
    db.init_db()
    assert journal.load('s', 'r', IDENTITY) == (FILES, HISTORY)
    journal.save('s', 'r', IDENTITY, {}, HISTORY[-1:])
    assert journal.load('s', 'r', IDENTITY) == ({}, HISTORY[-1:])


def test_session_and_run_scoping():
    journal.save('s', 'r', (), FILES, HISTORY)
    assert journal.load('other', 'r', ()) == ({}, [])
    assert journal.load('s', 'different', ()) == ({}, [])
    journal.save('other', 'r', IDENTITY, {}, HISTORY[:1])
    assert journal.load('s', 'r', ()) == (FILES, HISTORY)


@pytest.mark.parametrize('other', [(), IDENTITY[:-1] + ((0, 'def'),)])
def test_project_mismatch_cannot_read_or_replace(other):
    journal.save('s', 'r', IDENTITY, FILES, HISTORY)
    with pytest.raises(RuntimeError, match='identity mismatch'):
        journal.load('s', 'r', other)
    with pytest.raises(RuntimeError, match='identity mismatch'):
        journal.save('s', 'r', other, {}, [])
    assert journal.load('s', 'r', IDENTITY) == (FILES, HISTORY)


@pytest.mark.parametrize('fk', [0, 1])
def test_session_deletion_and_late_worker(fk):
    journal.save('s', 'r', (), FILES, HISTORY)
    journal.save('other', 'r', (), FILES, HISTORY)
    with db.get_db_ctx() as conn:
        conn.execute(f'PRAGMA foreign_keys={fk}')
        conn.execute("DELETE FROM chat_sessions WHERE id='s'")
        conn.commit()
    with pytest.raises(RuntimeError, match='session deleted'):
        journal.save('s', 'r', (), FILES, HISTORY)
    assert journal.load('s', 'r', ()) == ({}, [])
    assert journal.load('other', 'r', ()) == (FILES, HISTORY)


@pytest.mark.parametrize('bad', ['private malformed text', '{"files":{"x":"ab"},"history":[]}'])
def test_corrupt_checkpoint_fails_closed(bad):
    journal.save('s', 'r', (), {}, [])
    with db.get_db_ctx() as conn:
        conn.execute('UPDATE build_journal SET snapshot=?', (bad,))
        conn.commit()
    with pytest.raises(RuntimeError, match='Invalid Build journal') as err:
        journal.load('s', 'r', ())
    assert bad not in str(err.value)


def test_database_diagnostics_redacted_before_context_exit(monkeypatch):
    class Failed:
        def execute(self, *args):
            raise ValueError('private source data')

    @contextmanager
    def failing_db():
        with pytest.raises(RuntimeError) as error:
            yield Failed()
        assert 'private' not in str(error.value)
        raise error.value

    monkeypatch.setattr(journal, 'get_db_ctx', failing_db)
    with pytest.raises(RuntimeError, match='Cannot save'):
        journal.save('s', 'r', (), FILES, HISTORY)
    with pytest.raises(RuntimeError, match='Cannot read'):
        journal.load('s', 'r', ())
