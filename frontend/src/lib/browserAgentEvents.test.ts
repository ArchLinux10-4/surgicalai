import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { publishBrowserAgentEvent, subscribeBrowserAgentEvents } from './browserAgentEvents.ts'

describe('browserAgentEvents', () => {
  it('delivers events until unsubscribed', () => {
    const seen: string[] = []
    const off = subscribeBrowserAgentEvents((ev) => { seen.push(ev.kind) })
    publishBrowserAgentEvent({ kind: 'action', sessionId: 's', action: 'click', target: 'e1', ok: true, url: '' })
    off()
    publishBrowserAgentEvent({ kind: 'action', sessionId: 's', action: 'click', target: 'e1', ok: true, url: '' })
    assert.deepEqual(seen, ['action'])
  })
})
