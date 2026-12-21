import assert from 'node:assert/strict'
import test from 'node:test'
import { ApplyAtomicError, ATOMIC_CONFLICT_HINT, summarizeApply } from './applyOutcome.ts'

test('all files saved', () => {
  const s = summarizeApply([{ name: 'a/b.ts', applied: 2, failed: 0 }, { name: 'c.ts', applied: 1, failed: 0 }])
  assert.equal(s.severity, 'success')
  assert.equal(s.title, 'Applied 3 changes across 2 files')
})

test('a mixed batch names the failed file and keeps the saved ones', () => {
  const s = summarizeApply([
    { name: 'backend/database.py', applied: 2, failed: 0 },
    { name: 'frontend/src/components/ChatPanel.tsx', applied: 0, failed: 1, atomic: true },
  ])
  assert.equal(s.severity, 'partial')
  assert.ok(s.title.includes('Applied 2 changes'))
  assert.deepEqual(s.lines, [`ChatPanel.tsx: ${ATOMIC_CONFLICT_HINT}`])
  assert.ok(!s.title.toLowerCase().includes('nothing was applied'))
})

test('everything failed', () => {
  const s = summarizeApply([{ name: 'x.ts', applied: 0, failed: 0, error: 'HTTP 500' }])
  assert.equal(s.severity, 'error')
  assert.deepEqual(s.lines, ['x.ts: HTTP 500'])
})

test('empty input and the typed error', () => {
  assert.equal(summarizeApply([]).severity, 'none')
  const e = new ApplyAtomicError(['c1'])
  assert.equal(e.message, ATOMIC_CONFLICT_HINT)
  assert.deepEqual(e.failedIds, ['c1'])
  assert.ok(!e.message.toLowerCase().includes('refresh'))
})
