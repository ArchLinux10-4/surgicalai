import test from 'node:test'
import assert from 'node:assert/strict'
import { activeRepair, elapsed, recordProgress, repairLabel } from './healProgress.ts'
import { turnGuard } from '../api/turnGuard.ts'
import { buildCoverage } from './buildCoverage.ts'

test('fixing without a diff: forward region number, heartbeat and phase-local clock', () => {
  const event = { phase: 'fixing', filename: 'Panel.tsx', symbol: 'doStream', round: 1, rounds: 2,
    window: 12, windows: 13, start_line: 81, end_line: 92, detail: 'Checking callers' }
  const review = recordProgress({}, 'a', { phase: 'checking' }, 100)
  assert.equal(activeRepair(review), null)
  const start = recordProgress(review, 'a', event, 2000)
  const heartbeat = recordProgress(start, 'a', { ...event, heartbeat: true }, 279000)
  const frame = activeRepair(heartbeat)
  assert.ok(frame)
  assert.equal(frame.updatedAt, 279000)
  assert.equal(elapsed(279000, frame.at), '4:37')
  assert.equal(repairLabel(frame), 'Region 12 of 13 · L81–92 · Round 1 of 2')
  assert.equal(repairLabel({ window: 0, windows: 13 }), '')
  assert.equal(activeRepair(heartbeat, { a: { verdict: 'blocked' } }), null)
})

test('newest same-tick event wins, not insertion order or a stale sibling', () => {
  const a = recordProgress({}, '1', { phase: 'fixing' }, 5)
  const b = recordProgress(a, '2', { phase: 'fixing' }, 5)
  const frames = recordProgress(b, '1', { phase: 'fixing', window: 1 }, 5)
  assert.equal(activeRepair(frames)?.change_id, '1')
  assert.equal(activeRepair(frames, { '1': {} }), null)
  assert.equal(activeRepair({}), null)
})

test('Stop suppresses late frames and completion; disconnect during QA cannot drain queued sends', () => {
  const controller = new AbortController()
  const stopped = turnGuard(controller.signal)
  stopped.progress()
  controller.abort()
  assert.equal(stopped.live(), false)
  assert.equal(stopped.finish(), 'ignore')
  const disconnected = turnGuard(new AbortController().signal)
  disconnected.progress()
  assert.equal(disconnected.finish(), 'interrupted')
  assert.equal(disconnected.finish(), 'ignore')
  const clean = turnGuard(new AbortController().signal)
  clean.progress()
  clean.reviewed()
  assert.equal(clean.finish(), 'done')
  assert.equal(clean.live(), false)
})

test('success requires positive coverage with no unresolved tasks, even after retries', () => {
  const held = { filename: 'db.py', symbol: 'init', reason: 'Migration missing' }
  const tasks = [{ ...held, status: 'pending' }]
  const result = buildCoverage({ coverage: { ok: false, pending: [held] }, tasks })
  assert.equal(result.complete, false)
  assert.equal(result.message, '1 step unfinished · db.py: Migration missing')
  assert.equal(buildCoverage({}).complete, false)
  assert.equal(buildCoverage({ coverage: { ok: true, missing: [held] } }).complete, false)
  assert.equal(buildCoverage({ coverage: { ok: true }, phase: 'complete', tasks: [{ status: 'cancelled' }] }).complete, false)
  assert.equal(buildCoverage({ coverage: { ok: true }, phase: 'complete', tasks: [{ status: 'done' }] }).complete, true)
})
