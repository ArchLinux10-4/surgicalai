import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { cancelNotice, isAbortError } from './imageCancel.ts'

describe('isAbortError', () => {
  it('detects AbortError', () => {
    assert.equal(isAbortError({ name: 'AbortError' }), true)
    assert.equal(isAbortError(new DOMException('aborted', 'AbortError')), true)
    assert.equal(isAbortError(new Error('x')), false)
  })
})

describe('cancelNotice', () => {
  it('covers each branch', () => {
    assert.match(cancelNotice(null), /did not answer/)
    assert.match(cancelNotice({ found: false }), /already finished/)
    assert.match(cancelNotice({ found: true, confirmed: true }), /confirmed/)
    assert.match(cancelNotice({ found: true, mode: 'background' }), /not confirmed/)
    assert.match(cancelNotice({ found: true, mode: 'pending_or_blocking' }), /may still finish/)
  })
})