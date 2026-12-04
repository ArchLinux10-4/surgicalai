import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { intraLineHighlight, pairChangeBlocks } from './intraline.ts'

describe('intraLineHighlight', () => {
  it('highlights the changed token when the lines mostly match', () => {
    const highlight = intraLineHighlight('const name = createMock()', 'const name = createMockApi()')
    assert.ok(highlight.add.some((span) => {
      const slice = 'const name = createMockApi()'.slice(span.start, span.end)
      return slice.includes('Api')
    }))
    assert.equal(highlight.del.length > 0 || highlight.add.length > 0, true)
  })

  it('falls back to the middle slice when overlap is below 0.4', () => {
    const highlight = intraLineHighlight('aaaa', 'zzzz')
    assert.deepEqual(highlight.del, [{ start: 0, end: 4 }])
    assert.deepEqual(highlight.add, [{ start: 0, end: 4 }])
  })

  it('uses the prefix and suffix when a line is over the token cap', () => {
    const del = 'keep ' + 'a '.repeat(210) + 'tail'
    const add = 'keep ' + 'b '.repeat(210) + 'tail'
    const highlight = intraLineHighlight(del, add)
    const slice = add.slice(highlight.add[0].start, highlight.add[0].end)
    assert.equal(highlight.add[0].start, 'keep '.length)
    assert.equal(slice.includes('tail'), false)
    assert.equal(slice.startsWith('b'), true)
  })

  it('pairs the i-th deleted row with the i-th added row', () => {
    const rows = [
      { t: 'del', x: 'const a = 1' },
      { t: 'del', x: 'const b = 2' },
      { t: 'add', x: 'const a = 3' },
      { t: 'add', x: 'const b = 4' },
    ]
    const paired = pairChangeBlocks(rows)
    const first = paired.get(2) || []
    const text = rows[2].x
    assert.ok(first.some((span) => text.slice(span.start, span.end).includes('3')))
    const second = paired.get(3) || []
    assert.ok(second.some((span) => rows[3].x.slice(span.start, span.end).includes('4')))
  })
})
