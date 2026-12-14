import assert from 'node:assert/strict'
import test from 'node:test'
import { nextRestore } from './lastUrlRestore.ts'

test('restores once when the panel opens on a blank native tab', () => {
  assert.deepEqual(nextRestore('native', '', false), { restore: true, handled: true })
})

test('a new blank tab later in the same panel stays blank', () => {
  let handled = false
  let step = nextRestore('native', 'https://a.com/', handled) // panel opened on a loaded page
  assert.deepEqual(step, { restore: false, handled: true })
  handled = step.handled
  step = nextRestore('native', '', handled) // user opens a new tab
  assert.deepEqual(step, { restore: false, handled: true })
})

test('after the first restore a blank tab is never restored again', () => {
  const first = nextRestore('native', '', false)
  assert.equal(nextRestore('native', '', first.handled).restore, false)
})

test('waits while the browser is not native yet, without using up the restore', () => {
  assert.deepEqual(nextRestore('connecting', '', false), { restore: false, handled: false })
  assert.deepEqual(nextRestore('stream', '', false), { restore: false, handled: false })
  assert.deepEqual(nextRestore('native', '', false), { restore: true, handled: true })
})
