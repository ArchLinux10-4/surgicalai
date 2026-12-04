import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { hunkFromEvent, liveCardToHunks } from './hunks.ts'

describe('liveCardToHunks', () => {
  it('numbers old lines from startLine and keeps two lines of context', () => {
    const original = ['a', 'b', 'c', 'd', 'e', 'f', 'g'].join('\n')
    const hunks = liveCardToHunks({
      mode: 'symbol',
      status: 'done',
      original,
      oldCode: '',
      newCode: ['a', 'b', 'c', 'D', 'e', 'f', 'g'].join('\n'),
      startLine: 10,
    })
    assert.equal(hunks.length, 1)
    const deleted = hunks[0].rows.find((row) => row.t === 'del')
    const added = hunks[0].rows.find((row) => row.t === 'add')
    assert.equal(deleted?.x, 'd')
    assert.equal(deleted?.o, 13)
    assert.equal(added?.n, 13)
    const context = hunks[0].rows.filter((row) => row.t === 'ctx')
    assert.ok(context.length <= 4)
    assert.ok(context.some((row) => row.x === 'c'))
    assert.ok(context.some((row) => row.x === 'e'))
  })

  it('splits distant changes and records the skipped lines', () => {
    const lines = Array.from({ length: 20 }, (_, i) => `L${i + 1}`)
    const next = lines.slice()
    next[1] = 'L2b'
    next[16] = 'L17b'
    const hunks = liveCardToHunks({
      mode: 'symbol',
      status: 'done',
      original: lines.join('\n'),
      oldCode: '',
      newCode: next.join('\n'),
      startLine: 1,
    })
    assert.equal(hunks.length, 2)
    assert.ok((hunks[1].rows[0].elide || 0) > 0)
  })

  it('drops pending rows while a card is still writing', () => {
    const hunks = liveCardToHunks({
      mode: 'symbol',
      status: 'writing',
      original: 'alpha\nbeta\ngamma',
      oldCode: '',
      newCode: 'alpha\nBETA',
      startLine: 1,
    })
    const texts = hunks.flatMap((hunk) => hunk.rows.map((row) => row.x))
    assert.equal(texts.includes('gamma'), false)
    assert.equal(texts.includes('BETA'), true)
  })

  it('renders a new file as added rows', () => {
    const hunks = liveCardToHunks({
      mode: 'new_file',
      status: 'done',
      original: null,
      oldCode: '',
      newCode: 'one\ntwo',
      startLine: null,
    })
    assert.deepEqual(hunks[0].rows.map((row) => row.t), ['add', 'add'])
    assert.equal(hunks[0].rows[0].n, 1)
  })

  it('reads a backend hunk without inventing fields', () => {
    const hunk = hunkFromEvent({
      old_start: 4,
      new_start: 4,
      rows: [{ t: 'add', o: null, n: 4, x: 'next' }],
    })
    assert.equal(hunk.oldStart, 4)
    assert.equal(hunk.rows[0].x, 'next')
  })
})
