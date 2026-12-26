import test from 'node:test'
import assert from 'node:assert/strict'
import { cardTargets, proposalLine, proposalPathUrl, sandboxEntry } from './proposalPreview.ts'

test('a card is previewed by its change ids and new files', () => {
  assert.deepEqual(
    cardTargets({ changes_by_file: { a: { changes: [{ id: '1' }, {}] } }, new_files: [{ filename: 'n.jsx' }] }),
    ['1', 'n.jsx'],
  )
})

test('only app paths open on the preview server', () => {
  assert.equal(proposalPathUrl('https://localhost:5174/', '/?hero=brief'), 'https://localhost:5174/?hero=brief')
  for (const text of ['//evil.test', 'https://evil.test', 'src/App.jsx', '/a b']) {
    assert.equal(proposalPathUrl('https://localhost:5174/', text), null)
  }
  assert.equal(proposalPathUrl(null, '/x'), null)
})

test('a refusal says which files did not fit', () => {
  const line = proposalLine({
    available: false, reason: 'cannot_compose', message: 'Nothing was previewed.', state: 'idle', url: null,
    need_confirm: false, startup_files: [], failures: ['a.js: no match'], files: [], log_tail: '',
  })
  assert.equal(line, 'Nothing was previewed. a.js: no match')
})

test('the sandbox renders a component first', () => {
  const file = (filename: string, file_id = 'x') => ({ file_id, filename, content: '' })
  assert.equal(sandboxEntry([file('a.css'), file('p.html'), file('B.jsx')])?.filename, 'B.jsx')
  assert.equal(sandboxEntry([file('New.jsx', '')]), null)
})
