import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { buildChangeLedger } from './changeLedger.ts'

describe('buildChangeLedger', () => {
  it('returns clean when all changes applied', () => {
    const ledger = buildChangeLedger({
      sessionId: 's1',
      appliedIds: new Set(['c1']),
      sessionFiles: [{ id: 'f1', filename: 'a.py', disk_state: 'applied' }],
      messages: [{
        id: 'm1',
        message_type: 'natural_result',
        surgical_data: JSON.stringify({
          changes_by_file: {
            'a.py': {
              filename: 'a.py',
              file_id: 'f1',
              changes: [{ id: 'c1', diff: '-a\n+b\n' }],
            },
          },
        }),
      }],
    })
    assert.equal(ledger.status, 'clean')
  })

  it('returns review when pending clean changes exist', () => {
    const ledger = buildChangeLedger({
      sessionId: 's1',
      appliedIds: new Set(),
      sessionFiles: [{ id: 'f1', filename: 'a.py', disk_state: null }],
      messages: [{
        id: 'm1',
        message_type: 'natural_result',
        surgical_data: JSON.stringify({
          changes_by_file: {
            a: { filename: 'a.py', file_id: 'f1', changes: [{ id: 'c1', diff: '-a\n+b\n' }] },
          },
        }),
      }],
    })
    assert.equal(ledger.status, 'review')
    assert.equal(ledger.cleanChanges, 1)
  })

  it('a resolved flagged change leaves the flagged count and the status clears', () => {
    const input = (resolvedIds: Set<string>) => ({
      sessionId: 's1',
      appliedIds: new Set(['c1']),
      resolvedIds,
      sessionFiles: [{ id: 'f1', filename: 'a.py', disk_state: 'applied' }],
      messages: [{
        id: 'm1',
        message_type: 'natural_result',
        surgical_data: JSON.stringify({
          changes_by_file: {
            'a.py': {
              filename: 'a.py', file_id: 'f1',
              changes: [
                { id: 'c1', diff: '-a\n+b\n' },
                { id: 'c2', diff: '-a\n+b\n', qa_result: { verdict: 'blocked' } },
              ],
            },
          },
        }),
      }],
    })
    const before = buildChangeLedger(input(new Set()))
    assert.equal(before.flaggedChanges, 1)
    assert.equal(before.status, 'flagged')
    const after = buildChangeLedger(input(new Set(['c2'])))
    assert.equal(after.flaggedChanges, 0)
    assert.equal(after.status, 'clean')
  })
})
