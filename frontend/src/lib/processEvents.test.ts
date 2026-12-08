import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { publishProcessEvent, subscribeProcessEvents } from './processEvents.ts'

describe('processEvents', () => {
  it('delivers pub/sub', () => {
    let seen = 0
    const off = subscribeProcessEvents(() => { seen += 1 })
    publishProcessEvent({ kind: 'update', sessionId: 's', payload: { process_id: 'p' } })
    off()
    assert.equal(seen, 1)
  })
})