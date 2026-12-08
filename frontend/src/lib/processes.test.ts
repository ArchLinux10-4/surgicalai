import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { applyProcessUpdate, buildProcessQuestion } from './processes.ts'

describe('processes', () => {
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