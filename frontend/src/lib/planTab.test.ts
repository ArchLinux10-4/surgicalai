import test from 'node:test'
import assert from 'node:assert/strict'
import { shouldQueueAfterStart } from './planTab.ts'

test('a run with no pending tasks is not sent to execute-task', () => {
  assert.equal(shouldQueueAfterStart({ ok: false, mode: 'no_tasks' }), false)
  assert.equal(shouldQueueAfterStart({ ok: true, mode: 'server' }), false)
  assert.equal(shouldQueueAfterStart({ ok: false, mode: 'disabled' }), true)
})