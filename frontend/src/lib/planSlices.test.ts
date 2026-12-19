import test from 'node:test'
import assert from 'node:assert/strict'
import { applyPlanEventToSlice, emptyPlanSlice, sliceFromPayload } from './planSlices.ts'

const base = emptyPlanSlice('s1')

test('plan_step updates one task and can enter implementing', () => {
  const start = { ...base, tasks: [{ id: 't1', status: 'pending', filename: 'a.py', symbol: 'f' } as any] }
  const next = applyPlanEventToSlice(start, { type: 'plan_step', task_id: 't1', status: 'running', run_id: 'r' })
  assert.equal(next.tasks[0].status, 'running')
  assert.equal(next.phase, 'implementing')
  assert.equal(next.runId, 'r')
  assert.equal(next.sessionId, 's1')
})

test('plan_step_result stamps the matching file and symbol only', () => {
  const start = {
    ...base,
    tasks: [
      { id: 't1', filename: 'a.py', symbol: 'f', status: 'running' } as any,
      { id: 't2', filename: 'b.py', symbol: 'g', status: 'pending' } as any,
    ],
  }
  const next = applyPlanEventToSlice(start, {
    type: 'plan_step_result', filename: 'a.py', symbol: 'f', added: 3, removed: 1, diff: '+x',
  })
  assert.equal(next.tasks[0].delivered, true)
  assert.equal(next.tasks[0].added, 3)
  assert.equal(next.tasks[1].delivered, undefined)
})

test('plan_questions leaves the slice alone; plan_missing leaves the plan alone but records why', () => {
  const next = applyPlanEventToSlice(base, { type: 'plan_questions', questions: [] })
  assert.equal(next, base)
  const missing = applyPlanEventToSlice(base, { type: 'plan_missing' })
  assert.equal(missing.markdown, base.markdown)
  assert.deepEqual(missing.tasks, base.tasks)
  assert.equal(missing.lastUpdate?.kind, 'missing')
})

test('plan_ready replaces tasks and records the plan id', () => {
  const next = applyPlanEventToSlice(base, {
    type: 'plan_ready',
    plan_id: 'p1',
    run_id: 'r1',
    phase: 'ready',
    title: 'Retry',
    markdown: '# Retry',
    version: 2,
    tasks: [{ id: 't', filename: 'a.py', symbol: 'f' }],
  })
  assert.equal(next.planId, 'p1')
  assert.equal(next.title, 'Retry')
  assert.equal(next.phase, 'ready')
  assert.equal(next.tasks.length, 1)
})

test('plan_updated replaces the checklist', () => {
  const start = { ...base, tasks: [{ id: 'old', filename: 'a.py', symbol: 'f' } as any], phase: 'ready' as const }
  const next = applyPlanEventToSlice(start, {
    type: 'plan_updated', run_id: 'r2', tasks: [{ id: 'new', filename: 'b.py', symbol: 'g' }],
  })
  assert.equal(next.tasks[0].id, 'new')
  assert.equal(next.runId, 'r2')
})

test('plan_coverage keeps delivered line counts', () => {
  const start = {
    ...base,
    tasks: [{ id: 't', filename: 'a.py', symbol: 'f', delivered: true, added: 4, removed: 1, diff: 'd' } as any],
  }
  const next = applyPlanEventToSlice(start, {
    type: 'plan_coverage',
    coverage: { ok: true },
    phase: 'complete',
    run_id: 'r',
    tasks: [{ id: 't2', filename: 'a.py', symbol: 'f', status: 'done' }],
  })
  assert.equal(next.phase, 'complete')
  assert.equal(next.tasks[0].delivered, true)
  assert.equal(next.tasks[0].added, 4)
})

test('plan_failed keeps delivered rows and falls back to ready', () => {
  const start = {
    ...base,
    tasks: [{ filename: 'a.py', symbol: 'f', delivered: true, added: 1 } as any],
  }
  const next = applyPlanEventToSlice(start, {
    type: 'plan_failed',
    tasks: [{ filename: 'a.py', symbol: 'f', status: 'pending' }],
  })
  assert.equal(next.phase, 'ready')
  assert.equal(next.tasks[0].delivered, true)
})

test('plan_unchanged and plan_locked set phase', () => {
  const unchanged = applyPlanEventToSlice(base, { type: 'plan_unchanged', run_id: 'r', tasks: [{ id: 't' }] })
  assert.equal(unchanged.phase, 'ready')
  const locked = applyPlanEventToSlice(base, { type: 'plan_locked', phase: 'implementing', tasks: [] })
  assert.equal(locked.phase, 'implementing')
})

test('sliceFromPayload hydrates an orphan', () => {
  const slice = sliceFromPayload('s9', {
    plan_id: 'p',
    title: 'Keep',
    markdown: '# Keep',
    phase: 'ready',
    orphaned: true,
    chat_title: 'Old chat',
    missing_files: [],
    tasks: [],
  })
  assert.equal(slice.orphaned, true)
  assert.equal(slice.chatTitle, 'Old chat')
  assert.equal(slice.planId, 'p')
  assert.equal(slice.sessionId, 's9')
})

test('sliceFromPayload carries the folder a deleted chat saved', () => {
  const slice = sliceFromPayload('s9', {
    plan_id: 'p', markdown: '# K', phase: 'ready', orphaned: true, tasks: [],
    repository_id: 'r1', repository_name: 'alpha', repository_available: true,
  })
  assert.deepEqual(slice.folder, { id: 'r1', name: 'alpha', available: true })
})

test('sliceFromPayload has no folder when none was saved', () => {
  const slice = sliceFromPayload('s9', { plan_id: 'p', markdown: '# K', phase: 'ready', tasks: [], repository_id: '' })
  assert.equal(slice.folder, null)
})
