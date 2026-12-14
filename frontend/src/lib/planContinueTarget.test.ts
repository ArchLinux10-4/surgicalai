import test from 'node:test'
import assert from 'node:assert/strict'
import { continueNote, continueTarget } from './planContinueTarget.ts'

const repos = [
  { id: 'a', name: 'alpha' },
  { id: 'b', name: 'beta', missing: true },
  { id: 'c', name: 'gamma', removed: true },
]

test('plan with an available folder uses it and ignores the active chat', () => {
  const t = continueTarget({ id: 'a', name: 'alpha', available: true }, 'b', repos)
  assert.deepEqual(t, { kind: 'plan_folder', name: 'alpha' })
})

test('plan whose folder is gone is blocked, not swapped for the active folder', () => {
  const t = continueTarget({ id: 'x', name: 'old', available: false }, 'a', repos)
  assert.deepEqual(t, { kind: 'folder_unavailable', name: 'old' })
})

test('old plan with no saved folder falls back to the active chat folder', () => {
  const t = continueTarget(null, 'a', repos)
  assert.deepEqual(t, { kind: 'active_chat_folder', name: 'alpha', repositoryId: 'a' })
})

test('old plan does not fall back to a missing or removed folder', () => {
  assert.equal(continueTarget(null, 'b', repos).kind, 'none')
  assert.equal(continueTarget(null, 'c', repos).kind, 'none')
  assert.equal(continueTarget(null, null, repos).kind, 'none')
})

test('notes name the folder and are empty when there is none', () => {
  assert.match(continueNote({ kind: 'plan_folder', name: 'alpha' }), /alpha/)
  assert.match(continueNote({ kind: 'folder_unavailable', name: 'old' }), /not open/)
  assert.match(continueNote({ kind: 'active_chat_folder', name: 'alpha', repositoryId: 'a' }), /current chat/)
  assert.equal(continueNote({ kind: 'none' }), '')
})
