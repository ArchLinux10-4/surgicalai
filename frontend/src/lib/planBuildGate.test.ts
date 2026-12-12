import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { canStartBuild } from './planBuildGate.ts'

describe('canStartBuild', () => {
  it('blocks without session', () => {
    const r = canStartBuild({
      sessionId: null,
      runId: 'r1',
      tasks: [],
      phase: 'ready',
      inFlightSessions: new Set(),
    })
    assert.equal(r.ok, false)
  })

  it('recovers run id from task row', () => {
    const r = canStartBuild({
      sessionId: 's1',
      runId: null,
      tasks: [{ id: 't1', run_id: 'run-abc' } as any],
      phase: 'ready',
      inFlightSessions: new Set(),
    })
    assert.equal(r.ok, true)
    if (r.ok) assert.equal(r.runId, 'run-abc')
  })

  it('blocks when this session is in flight', () => {
    const r = canStartBuild({
      sessionId: 's1',
      runId: 'r1',
      tasks: [],
      phase: 'ready',
      inFlightSessions: new Set(['s1']),
    })
    assert.equal(r.ok, false)
  })

  it('blocks an orphaned plan', () => {
    const r = canStartBuild({
      sessionId: 's1',
      runId: 'r1',
      tasks: [],
      phase: 'ready',
      inFlightSessions: new Set(),
      orphaned: true,
    })
    assert.equal(r.ok, false)
    if (!r.ok) assert.match(r.reason, /Continue in new chat/)
  })

  it('allows another session while s2 is in flight', () => {
    const r = canStartBuild({
      sessionId: 's1',
      runId: 'r1',
      tasks: [],
      phase: 'ready',
      inFlightSessions: new Set(['s2']),
    })
    assert.equal(r.ok, true)
  })
})