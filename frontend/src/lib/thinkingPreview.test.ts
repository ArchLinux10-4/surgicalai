import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { thinkingPreview } from './thinkingPreview.ts'

describe('thinkingPreview', () => {
  it('returns empty for empty input', () => {
    assert.equal(thinkingPreview(''), '')
  })

  it('returns trimmed short text', () => {
    assert.equal(thinkingPreview('  hello world  '), 'hello world')
  })

  it('normalizes round separators', () => {
    assert.equal(thinkingPreview('a\n\n---\n\nb'), 'a\nb')
  })

  it('strips markdown markers', () => {
    assert.equal(thinkingPreview('**Plan** the `fix`'), 'Plan the fix')
  })

  it('caps long input at maxChars and keeps tail', () => {
    const long = 'word '.repeat(1000)
    const out = thinkingPreview(long, 360)
    assert.ok(out.length <= 360)
    assert.equal(out.endsWith('word'), true)
  })

  it('does not start with whitespace after truncation', () => {
    const long = 'x '.repeat(2000)
    const out = thinkingPreview(long, 80)
    assert.ok(!/^\s/.test(out))
  })
})