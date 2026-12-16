import test from 'node:test'
import assert from 'node:assert/strict'
import { keepUnlessStopped, sessionsThatStopped } from './staleApprovals.ts'

test('a run that stops streaming is reported once it is false or gone', () => {
  const prev = { a: { isStreaming: true }, b: { isStreaming: true }, c: { isStreaming: false } }
  assert.deepEqual(sessionsThatStopped(prev, { a: { isStreaming: false }, b: { isStreaming: true } }), ['a'])
  assert.deepEqual(sessionsThatStopped(prev, { b: { isStreaming: true } }).sort(), ['a'])
  assert.deepEqual(sessionsThatStopped(prev, {}).sort(), ['a', 'b'])
})

test('runs that keep streaming or start streaming are not reported', () => {
  assert.deepEqual(sessionsThatStopped({ a: { isStreaming: true } }, { a: { isStreaming: true } }), [])
  assert.deepEqual(sessionsThatStopped({}, { a: { isStreaming: true } }), [])
  assert.deepEqual(sessionsThatStopped({ a: { isStreaming: false } }, { a: { isStreaming: false } }), [])
})

test('only the stopped session loses its approval card', () => {
  const slot = { sessionId: 'a', command: 'ls' }
  assert.equal(keepUnlessStopped(slot, ['a']), null)
  assert.equal(keepUnlessStopped(slot, ['b']), slot)
  assert.equal(keepUnlessStopped(null, ['a']), null)
})
