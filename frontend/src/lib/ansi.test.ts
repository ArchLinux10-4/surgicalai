import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { parseAnsi, stripAnsi } from './ansi.ts'

describe('ansi', () => {
  it('strips codes', () => {
    assert.equal(stripAnsi('\x1b[31mhi\x1b[0m'), 'hi')
  })
  it('parses red text', () => {
    const segs = parseAnsi('\x1b[31merr\x1b[0m')
    assert.equal(segs.map(s => s.text).join(''), 'err')
  })
})