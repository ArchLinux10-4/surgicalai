import test from 'node:test'
import assert from 'node:assert/strict'
import {
  agoLabel,
  asPlanStatus,
  changeRows,
  noteDetail,
  noteFromPlanEvent,
  noteHeadline,
  replacesReplyText,
  rowChangeFor,
  rowChangeIndex,
  statusLabel,
} from './planUpdateNote.ts'
import { applyPlanEventToSlice, emptyPlanSlice, planMatchesServer } from './planSlices.ts'

test('limited review is not a full confirmation, even with a saved or unchanged plan', () => {
  for (const kind of ['created', 'updated', 'unchanged'] as const) {
    const note = { kind, lookup_end: 'rounds' as const }
    assert.match(noteDetail(note), /unverified/)
    assert.notEqual(noteHeadline(note), 'No changes needed')
  }
  const note = { kind: 'missing', lookup_end: 'incomplete', text: 'No changes saved.' }
  assert.deepEqual(noteFromPlanEvent({ type: 'plan_missing', note }), note)
})

const updated = {
  kind: 'updated' as const,
  version: 3,
  verified: true,
  change: {
    previous_version: 2,
    steps_after: 3,
    added: [{ label: 'a.py · f', filename: 'a.py', symbol: 'f' }],
    changed: [{ label: 'b.py · g', filename: 'b.py', symbol: 'g', after: 'new text' }],
    removed: [{ label: 'c.py · h', filename: 'c.py', symbol: 'h' }],
    summary: '1 step added, 1 changed, 1 removed',
  },
}

test('headline and detail say what happened', () => {
  assert.equal(noteHeadline(updated), 'Plan updated · v3')
  assert.equal(noteDetail(updated), 'From v2. 1 step added, 1 changed, 1 removed')
  assert.equal(noteHeadline({ kind: 'created', version: 1 }), 'Plan created · v1')
  assert.equal(noteDetail({ kind: 'created', change: { steps_after: 1 } }), '1 step saved to the Plan tab.')
  assert.equal(noteHeadline({ kind: 'unchanged' }), 'No changes needed')
  assert.equal(noteHeadline({ kind: 'kept' }), 'Plan not updated')
})

test('only saved or confirmed turns replace the reply text', () => {
  for (const k of ['created', 'updated', 'unchanged'] as const) assert.equal(replacesReplyText(k), true)
  for (const k of ['kept', 'locked', 'missing'] as const) assert.equal(replacesReplyText(k), false)
})

test('change rows list adds, edits, removals and count the rest', () => {
  const { rows, more } = changeRows(updated.change, 2)
  assert.deepEqual(rows.map((r) => r.mark), ['+', '~'])
  assert.equal(more, 1)
  assert.deepEqual(changeRows(null), { rows: [], more: 0 })
})

test('row index marks touched rows, only for updates', () => {
  const idx = rowChangeIndex(updated)
  assert.equal(rowChangeFor(idx, { filename: 'a.py', symbol: 'f' }), 'added')
  assert.equal(rowChangeFor(idx, { filename: 'b.py', symbol: 'g' }), 'changed')
  assert.equal(rowChangeFor(idx, { filename: 'c.py', symbol: 'h' }), null)
  assert.equal(rowChangeIndex({ kind: 'created' }).size, 0)
})

test('events become notes; plan_missing gets a local one', () => {
  assert.equal(noteFromPlanEvent({ type: 'plan_missing' })?.kind, 'missing')
  assert.equal(noteFromPlanEvent({ type: 'plan_updated', note: updated })?.kind, 'updated')
  assert.equal(noteFromPlanEvent({ type: 'plan_updated', note: { kind: 'bogus' } }), null)
  assert.equal(noteFromPlanEvent({ type: 'plan_updated' }), null)
})

test('status stages parse and label; anything else clears', () => {
  assert.deepEqual(asPlanStatus({ stage: 'reviewing', version: 2 }), { stage: 'reviewing', version: 2 })
  assert.equal(asPlanStatus({ stage: 'idle' }), null)
  assert.equal(statusLabel({ stage: 'saving' }), 'Saving the plan')
})

test('slice shows each stage, then the result clears it and keeps the note', () => {
  let s = emptyPlanSlice('s1')
  s = applyPlanEventToSlice(s, { type: 'plan_status', stage: 'reviewing', version: 2 })
  assert.equal(s.status?.stage, 'reviewing')
  s = applyPlanEventToSlice(s, { type: 'plan_status', stage: 'updating' })
  assert.equal(s.status?.stage, 'updating')
  s = applyPlanEventToSlice(s, { type: 'plan_status', stage: 'saving' })
  s = applyPlanEventToSlice(s, {
    type: 'plan_updated', version: 3, markdown: '# T\nbody', title: 'T', plan_id: 'p', run_id: 'r',
    phase: 'ready', tasks: [], note: updated,
  })
  assert.equal(s.status, null)
  assert.equal(s.version, 3)
  assert.equal(s.lastUpdate?.kind, 'updated')
  assert.ok(s.lastUpdateAt)
  s = applyPlanEventToSlice(s, { type: 'plan_step_result', filename: 'x', symbol: 'y' })
  assert.equal(s.lastUpdate?.kind, 'updated')
})

test('a failed turn clears the stage and records why', () => {
  let s = emptyPlanSlice('s1')
  s = applyPlanEventToSlice(s, { type: 'plan_status', stage: 'saving' })
  s = applyPlanEventToSlice(s, { type: 'plan_missing' })
  assert.equal(s.status, null)
  assert.equal(s.lastUpdate?.kind, 'missing')
})

test('unchanged keeps the plan and records the no-op', () => {
  let s = emptyPlanSlice('s1')
  s = applyPlanEventToSlice(s, {
    type: 'plan_unchanged', reason: 'no_changes', version: 2, markdown: 'x', phase: 'ready', tasks: [],
    note: { kind: 'unchanged', version: 2 },
  })
  assert.equal(s.lastUpdate?.kind, 'unchanged')
  assert.equal(s.version, 2)
})

test('screen matches server only when version, text and steps agree', () => {
  const slice = { version: 2, markdown: 'a  b\nc', tasks: [{}, {}] as any[] }
  assert.equal(planMatchesServer(slice, { version: 2, markdown: 'a b c', tasks: [{}, {}] as any[] }), true)
  assert.equal(planMatchesServer(slice, { version: 3, markdown: 'a b c', tasks: [{}, {}] as any[] }), false)
  assert.equal(planMatchesServer(slice, { version: 2, markdown: 'a b d', tasks: [{}, {}] as any[] }), false)
  assert.equal(planMatchesServer(slice, { version: 2, markdown: 'a b c', tasks: [{}] as any[] }), false)
  assert.equal(planMatchesServer(slice, null), false)
})

test('ago label', () => {
  assert.equal(agoLabel(1000, 1000 + 10_000), 'just now')
  assert.equal(agoLabel(1000, 1000 + 3 * 60_000), '3 min ago')
  assert.equal(agoLabel(null, 5), '')
})
