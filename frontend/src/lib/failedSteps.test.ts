import test from 'node:test'
import assert from 'node:assert/strict'
import { failedStepsNotice, retryFailedStepsMessage } from './failedSteps.ts'

const step = { filename: 'a.jsx', symbol: 'Home', reason: 'syntax error' }

test('names what was and was not proposed', () => {
  assert.deepEqual(
    failedStepsNotice({ failed_steps: [step], changes_by_file: { 'b.jsx': {} } }),
    { missing: 'Home in a.jsx', proposed: 'b.jsx' },
  )
  assert.equal(failedStepsNotice({ failed_steps: [step] })?.proposed, '')
})

test('says nothing when nothing failed, or on a Build card', () => {
  assert.equal(failedStepsNotice({ failed_steps: [] }), null)
  assert.equal(failedStepsNotice({ failed_steps: [step], plan_review: true }), null)
})

test('the retry message leaves the edit method to the agent', () => {
  const text = retryFailedStepsMessage([step])
  assert.match(text, /Home in a\.jsx: syntax error/)
  assert.doesNotMatch(text, /line|old_code/)
})
