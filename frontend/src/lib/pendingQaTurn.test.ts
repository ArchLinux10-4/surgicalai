/**
 * Run from frontend/: node --experimental-strip-types --test src/lib/pendingQaTurn.test.ts
 */
import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { dispatchStreamChunk } from '../api/streamDispatch.ts'
import type { StreamHandlers } from '../api/streamDispatch.ts'
import { needsSavedResultAfterStream } from './pendingQaTurn.ts'

// Frame order recorded from a live healed Edit turn (WebSocket, Mac app path):
// smart_result(pending) → qa_progress → qa_note × N → qa_done → done.
// There is no second smart_result.
const RECORDED_DIFF_FIRST_TURN = [
  { type: 'smart_result', content: JSON.stringify({ qa_status: 'pending', changes_by_file: {} }) },
  { type: 'qa_progress', change_id: 'c1' },
  { type: 'qa_progress', change_id: 'c2' },
  { type: 'qa_note', level: 'info', change_id: 'c1' },
  { type: 'qa_note', level: 'info', change_id: 'c2' },
  { type: 'qa_done', risks: [] },
  { type: 'done', model: 'claude' },
]

/** Mirror what ChatPanel's result handler tracks for one turn. */
function replay(frames: any[]) {
  const turn = { sawPendingFrame: false, gotFinalResult: false }
  let results = 0
  const h = {
    onProgress: () => {},
    pushToken: () => {},
    onResult: (r: any) => {
      results += 1
      if (r?.qa_status === 'pending') turn.sawPendingFrame = true
      else turn.gotFinalResult = true
    },
    noteModel: () => {},
    fireDone: () => {},
    onError: () => {},
    setSteerLive: () => {},
    getSendToServer: () => null,
  } as unknown as StreamHandlers
  for (const f of frames) dispatchStreamChunk(f as any, h)
  return { turn, results }
}

describe('diff-first turn that ends on a pending frame', () => {
  it('delivers exactly one result frame, and it is pending', () => {
    const { turn, results } = replay(RECORDED_DIFF_FIRST_TURN)
    assert.equal(results, 1)
    assert.equal(turn.sawPendingFrame, true)
    assert.equal(turn.gotFinalResult, false)
  })

  it('asks for the saved, merged message', () => {
    const { turn } = replay(RECORDED_DIFF_FIRST_TURN)
    assert.equal(needsSavedResultAfterStream(turn), true)
  })

  it('does not reload when a final result arrived', () => {
    const { turn } = replay([
      ...RECORDED_DIFF_FIRST_TURN.slice(0, 1),
      { type: 'smart_result', content: JSON.stringify({ changes_by_file: {} }) },
      { type: 'done' },
    ])
    assert.equal(needsSavedResultAfterStream(turn), false)
  })

  it('does not reload a turn that never showed a pending card', () => {
    assert.equal(
      needsSavedResultAfterStream({ sawPendingFrame: false, gotFinalResult: false }),
      false,
    )
  })
})
