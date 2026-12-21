import assert from 'node:assert/strict'
import test from 'node:test'
import { buildPauseKind, buildPauseNotice, isConfirmedOutcome } from './buildPause.ts'

test('credit pause keeps the credit copy, including events without a reason', () => {
  for (const ev of [{ reason: 'credits' }, {}, null, undefined]) {
    const n = buildPauseNotice(ev as any)
    assert.equal(n.kind, 'credits')
    assert.equal(n.toastTitle, 'Credits ran out')
    assert.match(n.runError, /credits/i)
  }
})

test('question pause never mentions credits and sets no run error', () => {
  const n = buildPauseNotice({ reason: 'question' })
  assert.equal(n.kind, 'question')
  assert.ok(!/credit/i.test(n.toastTitle + n.toastBody))
  assert.equal(n.runError, '')
  assert.equal(buildPauseKind({ reason: 'question' }), 'question')
})

test('only a question pause counts as a confirmed outcome', () => {
  assert.equal(isConfirmedOutcome({ type: 'plan_coverage' }), true)
  assert.equal(isConfirmedOutcome({ type: 'plan_failed' }), true)
  assert.equal(isConfirmedOutcome({ type: 'build_paused', reason: 'question' }), true)
  assert.equal(isConfirmedOutcome({ type: 'build_paused', reason: 'credits' }), false)
  assert.equal(isConfirmedOutcome({ type: 'build_message' }), false)
})
