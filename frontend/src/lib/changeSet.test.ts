import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  canInclude, isClosed, isDone, statusLabel, summarizeChangeSet,
  type ChangeSnapshot, type ChangeStatus, type ProposedChange,
} from './changeSet.ts'

const change = (id: string, status: ChangeStatus, request = 1, file = 'a.tsx'): ProposedChange => ({
  id, kind: 'edit', message_id: 'm', request, request_label: `request ${request}`, file, file_id: 'f',
  symbol: id, status, reason: '', summary: '', added: 1, removed: 1, qa_score: null,
})
const snapshot = (changes: ProposedChange[], extra: Partial<ChangeSnapshot> = {}): ChangeSnapshot =>
  ({ revision: 'r', changes, unsaved: [], receipts: [], ...extra })

test('only ready changes are offered for apply, newest request first', () => {
  const s = summarizeChangeSet(snapshot([
    change('old', 'ready', 1), change('new', 'ready', 2, 'b.tsx'), change('qa', 'blocked'),
    change('gone', 'replaced'), change('left', 'not_included'), change('done', 'saved'),
  ]))
  assert.deepEqual(s.ready.map(c => c.id), ['old', 'new'])
  assert.deepEqual(s.groups.map(g => g.request), [2, 1])
  assert.equal(s.readyFiles, 2)
  assert.deepEqual(s.blocked.map(c => c.id), ['qa'])
  assert.deepEqual(s.leftOut.map(c => c.id), ['left'])
})

test('nothing is asked of the user once everything is done, replaced or removed', () => {
  assert.equal(summarizeChangeSet(snapshot([change('a', 'saved'), change('b', 'replaced'), change('c', 'removed')])).open, false)
  assert.equal(summarizeChangeSet(undefined).open, false)
  assert.equal(summarizeChangeSet(snapshot([change('a', 'no_fit')])).open, true)
  const unsaved = [{ file_id: 'f', file: 'a.tsx', state: 'pending', change_ids: ['a'] }]
  assert.equal(summarizeChangeSet(snapshot([change('a', 'applied')], { unsaved })).open, true)
})

test('each status says what it is and whether it can come back', () => {
  assert.equal(isDone('saved'), true)
  assert.equal(isDone('ready'), false)
  assert.equal(isClosed('replaced'), true)
  assert.equal(canInclude('not_included'), true)
  assert.equal(canInclude('no_fit'), false)
  assert.equal(statusLabel('not_included'), 'Not included')
})
