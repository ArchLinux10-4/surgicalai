import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { applyProcessUpdate, buildProcessQuestion, selectSessionRows } from './processes.ts'

describe('processes', () => {
  it('selector returns a stable reference when a chat has no processes', () => {
    // A new [] per call makes zustand 5 loop forever (React error #185).
    const state: Record<string, never[]> = {}
    assert.equal(selectSessionRows(state, 's1'), selectSessionRows(state, 's1'))
    assert.equal(selectSessionRows(state, null), selectSessionRows(state, 's2'))
  })
  it('selector returns the stored list when present', () => {
    const rows = [{ id: 'a', session_id: 's', seq_no: 1, name: 'x', command: 'x', cwd: '/', status: 'running' }]
    assert.equal(selectSessionRows({ s: rows }, 's'), rows)
  })
  it('merges updates by id', () => {
    const rows = applyProcessUpdate([], { process_id: 'a', session_id: 's', seq_no: 1, status: 'running' })
    assert.equal(rows.length, 1)
    assert.equal(rows[0].status, 'running')
  })
  it('builds ask message', () => {
    assert.match(buildProcessQuestion({
      id: 'a', session_id: 's', seq_no: 2, name: 'web', command: 'npm run dev', cwd: '/', status: 'running',
    }), /#2/)
  })
})