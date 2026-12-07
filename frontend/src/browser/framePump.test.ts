import assert from 'node:assert/strict'
import test from 'node:test'
import { createFrameGate, nextBinaryFrame, recordDecode, snapshotFrameMetrics, takeBinaryFrame } from './framePump.ts'

test('frames that arrive mid-decode collapse to the newest', () => {
  const gate = createFrameGate()
  const first = new ArrayBuffer(1)
  const second = new ArrayBuffer(2)
  const third = new ArrayBuffer(3)
  assert.equal(takeBinaryFrame(gate, first), first)
  assert.equal(takeBinaryFrame(gate, second), null)
  assert.equal(takeBinaryFrame(gate, third), null)
  assert.equal(nextBinaryFrame(gate), third)
  assert.equal(nextBinaryFrame(gate), null)
  assert.equal(gate.decoding, false)
})

test('recordDecode counts snapshot and sharp frames', () => {
  recordDecode(1000, 5, { snapshot: true })
  recordDecode(2000, 8, { snapshot: true, sharp: true })
  const m = snapshotFrameMetrics()
  assert.equal(m.snapshotFrames, 2)
  assert.equal(m.sharpFrames, 1)
})
