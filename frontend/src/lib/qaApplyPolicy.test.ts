import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { getApplyGate } from './qaApplyPolicy.ts'

const safe: any = { verdict: 'safe', qa_score: 9, summary: 'ok' }
const blockedLlm: any = { verdict: 'blocked', qa_score: 2, summary: 'missing await', block_sources: ['llm'] }
const blockedTsc: any = { verdict: 'blocked', qa_score: 1, summary: 'tsc: bad', block_sources: ['tsc'] }

describe('getApplyGate while the review is running', () => {
  it('does not allow apply when there is no result yet and the review is pending', () => {
    // This is the gap: the early Edit-mode card has qa_result null, and the
    // old gate called that "allowed", so unreviewed code could be applied.
    const g = getApplyGate(null, { qaPending: true })
    assert.equal(g.kind, 'pending')
    assert.equal(g.machineVerified, false)
  })

  it('treats undefined the same as null', () => {
    assert.equal(getApplyGate(undefined, { qaPending: true }).kind, 'pending')
  })

  it('allows apply once a safe result arrives, even if the card is still marked pending', () => {
    assert.equal(getApplyGate(safe, { qaPending: true }).kind, 'allowed')
  })

  it('keeps blocked results gated the same way while pending', () => {
    assert.equal(getApplyGate(blockedLlm, { qaPending: true }).kind, 'ack_required')
    assert.equal(getApplyGate(blockedTsc, { qaPending: true }).kind, 'hard_stop')
  })
})

describe('getApplyGate when the review is not running', () => {
  it('allows a change with no result (QA off, unfinished, old history)', () => {
    assert.equal(getApplyGate(null).kind, 'allowed')
    assert.equal(getApplyGate(null, { qaPending: false }).kind, 'allowed')
  })

  it('is unchanged for existing callers that pass no options', () => {
    assert.equal(getApplyGate(safe).kind, 'allowed')
    assert.equal(getApplyGate(blockedLlm).kind, 'ack_required')
    assert.equal(getApplyGate(blockedTsc).kind, 'hard_stop')
  })
})
