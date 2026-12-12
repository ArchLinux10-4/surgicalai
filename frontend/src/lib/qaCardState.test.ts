import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { qaCardState } from './qaCardState.ts'

describe('qaCardState', () => {
  it('is running before the first progress event', () => {
    const s = qaCardState({ qaStatus: 'pending', note: null, progress: null, now: 0 })
    assert.equal(s.kind, 'running')
  })

  it('shows progress counts', () => {
    const s = qaCardState({
      qaStatus: 'pending', note: null,
      progress: { phase: 'running', done: 3, total: 11, at: 1_000, model: 'claude-sonnet-5-5' },
      now: 13_000,
    })
    assert.deepEqual(s, { kind: 'running', done: 3, total: 11, elapsedS: 12, model: 'claude-sonnet-5-5' })
  })

  it('shows a fix round', () => {
    const s = qaCardState({
      qaStatus: 'pending', note: null, progress: { phase: 'fixing', round: 1, rounds: 2 }, now: 0,
    })
    assert.deepEqual(s, { kind: 'fixing', round: 1, rounds: 2 })
  })

  it('treats a skipped note as not run', () => {
    const s = qaCardState({
      qaStatus: 'pending', note: { verdict: 'skipped', skipped_reason: 'off' }, progress: null, now: 0,
    })
    assert.deepEqual(s, { kind: 'not_run', reason: 'off' })
  })

  it('treats a scored note as done', () => {
    const s = qaCardState({
      qaStatus: 'pending', note: { verdict: 'safe', qa_score: 9 }, progress: null, now: 0,
    })
    assert.equal(s.kind, 'done')
  })
})
