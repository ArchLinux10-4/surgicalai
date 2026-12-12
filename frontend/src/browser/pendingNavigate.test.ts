import assert from 'node:assert/strict'
import test from 'node:test'
import { takePending } from './pendingNavigate.ts'

test('takePending waits until the browser has started', () => {
  assert.equal(takePending(false, { url: 'http://localhost:5173/', nonce: 1 }, 0), null)
})

test('takePending returns the url once, then ignores the same nonce', () => {
  const pending = { url: 'http://localhost:5173/', nonce: 4 }
  assert.equal(takePending(true, pending, 0), 'http://localhost:5173/')
  assert.equal(takePending(true, pending, 4), null)
})

test('takePending follows a newer nonce and rejects an empty url', () => {
  assert.equal(takePending(true, { url: 'http://127.0.0.1:3000/', nonce: 5 }, 4), 'http://127.0.0.1:3000/')
  assert.equal(takePending(true, { url: '', nonce: 6 }, 5), null)
  assert.equal(takePending(true, null, 6), null)
})
