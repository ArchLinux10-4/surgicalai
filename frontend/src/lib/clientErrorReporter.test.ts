import assert from 'node:assert/strict'
import test from 'node:test'
import { basename, createClientErrorReporter } from './clientErrorReporter.ts'

test('de-duplicates by message and rate limits per window', () => {
  const sent: string[] = []
  let t = 0
  const handle = createClientErrorReporter({ report: (i) => sent.push(i.message), now: () => t, max: 3, windowMs: 1000 })
  assert.equal(handle({ kind: 'error', message: 'a' }), true)
  assert.equal(handle({ kind: 'error', message: 'a' }), false)
  assert.equal(handle({ kind: 'error', message: 'b' }), true)
  assert.equal(handle({ kind: 'error', message: 'c' }), true)
  assert.equal(handle({ kind: 'error', message: 'd' }), false)
  t = 2000
  assert.equal(handle({ kind: 'error', message: 'd' }), true)
  assert.deepEqual(sent, ['a', 'b', 'c', 'd'])
})

test('truncates and reports only the source basename', () => {
  let got: any = null
  const handle = createClientErrorReporter({ report: (i) => { got = i }, now: () => 0 })
  handle({ kind: 'unhandledrejection', message: 'x'.repeat(500), source: 'https://h/assets/app-123.js?v=1', line: 7 })
  assert.equal(got.message.length, 200)
  assert.equal(got.source, 'app-123.js')
  assert.equal(basename(undefined), '')
  assert.equal(handle({ kind: 'error', message: '' }), false)
})
