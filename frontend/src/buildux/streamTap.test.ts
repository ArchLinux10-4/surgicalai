import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { subscribe, tapStreamChunk, tapStreamStart, type TapEvent } from './streamTap.ts'

describe('streamTap', () => {
  it('stamps chunks with the stream that started them and ends once', () => {
    const seen: TapEvent[] = []
    const stop = subscribe((event) => seen.push(event))
    const tap = tapStreamStart('s1', { kind: 'smart', mode: 'edit', message: 'hi' })
    tap.chunk({ type: 'progress', content: 'Editing' })
    tap.end('done')
    tap.end('done')
    tapStreamChunk('s1', { type: 'progress' }, tap.streamSeq)
    stop()
    assert.equal(seen[0].type, 'start')
    assert.equal(seen[1].type, 'chunk')
    if (seen[1].type === 'chunk') assert.equal(seen[1].streamSeq, tap.streamSeq)
    assert.equal(seen.filter((event) => event.type === 'end').length, 1)
    assert.equal(seen[seen.length - 1].type, 'chunk')
  })

  it('ends aborted from the signal and ignores a listener that throws', () => {
    const reasons: string[] = []
    const stop = subscribe((event) => {
      if (event.type === 'end') reasons.push(event.reason)
      throw new Error('listener failed')
    })
    const signal = new AbortController()
    const tap = tapStreamStart('s2', { kind: 'plan', runId: 'r' }, signal.signal)
    signal.abort()
    tap.end('done')
    stop()
    assert.deepEqual(reasons, ['aborted'])
  })
})
