import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { applyQaHeal, pickHeal } from './qaHeal.ts'

const early = { id: 'c1', new_code: 'response = call_next(request)', diff: 'old', operations: [], qa_result: null }

describe('pickHeal', () => {
  it('returns the healed change only when it carries new code', () => {
    assert.equal(pickHeal({ change_id: 'c1' }), null)
    assert.equal(pickHeal({ healed_change: { diff: 'x' } }), null)
    assert.equal(pickHeal({ healed_change: 'nope' }), null)
    const heal = { new_code: 'response = await call_next(request)', diff: 'new' }
    assert.equal(pickHeal({ healed_change: heal }), heal)
  })
})

describe('applyQaHeal', () => {
  it('overlays the healed code, diff and operations but keeps id and qa_result', () => {
    const out = applyQaHeal(early, {
      id: 'other', qa_result: { qa_score: 1 }, new_code: 'response = await call_next(request)',
      diff: 'healed', operations: [{ find: 'a', replace: 'b' }],
    })
    assert.equal(out.id, 'c1')
    assert.equal(out.qa_result, null)
    assert.equal(out.new_code, 'response = await call_next(request)')
    assert.equal(out.diff, 'healed')
    assert.deepEqual(out.operations, [{ find: 'a', replace: 'b' }])
  })
  it('returns the same object when there is no heal and never mutates the input', () => {
    assert.equal(applyQaHeal(early, undefined), early)
    assert.equal(applyQaHeal(early, null), early)
    applyQaHeal(early, { new_code: 'x' })
    assert.equal(early.new_code, 'response = call_next(request)')
  })
})
