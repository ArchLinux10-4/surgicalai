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
})