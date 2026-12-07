import assert from 'node:assert/strict'
import { test } from 'node:test'
import { formatUsd, unpricedLabel } from './chatCost.ts'

test('formatUsd estimated prefix', () => {
  assert.equal(formatUsd('0.4200', true), '~$0.4200')
  assert.equal(formatUsd('0.0000', false), '$0.00')
})

test('unpricedLabel', () => {
  assert.equal(unpricedLabel(0), '')
  assert.equal(unpricedLabel(2), '2 calls not priced')
})