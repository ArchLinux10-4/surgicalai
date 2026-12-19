import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  cardsVisible,
  reduceRuns,
  stepCursor,
  withServerTasks,
  type RunEvent,
} from './buildReducer.ts'
import type { BuildRun } from './types.ts'

function runOf(runs: Record<string, BuildRun | null>, id: string): BuildRun {
  const value = runs[id]
  if (!value) throw new Error(`missing run ${id}`)
  return value
}

function fold(events: RunEvent[]) {
  return events.reduce((runs, event) => reduceRuns(runs, event), {} as Record<string, any>)
}

function ev(partial: RunEvent): RunEvent {
  return partial
}

describe('build reducer', () => {
  it('an old abort cannot stop a new plan; EOF alone cannot complete its running step', () => {
    const run = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 2, meta: { kind: 'plan' } }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 2, chunk: { type: 'build_step', id: 0, status: 'running' } }),
      ev({ type: 'end', sessionId: 's', now: 3, streamSeq: 1, reason: 'aborted' }),
      ev({ type: 'end', sessionId: 's', now: 4, streamSeq: 2, reason: 'done' }),
    ]).s
    assert.equal(run.status, 'partial')
    assert.equal(run.steps[0].status, 'skipped')
  })

  it('uses final verification even when the generated edit reported done', () => {
    const step = { id: 0, filename: 'Panel.tsx', symbol: 'Panel' }
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'edit', message: 'Build' } }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'build_steps', steps: [step] } }),
      ev({ type: 'chunk', sessionId: 's', now: 3, streamSeq: 1, chunk: { type: 'build_step', id: 0, status: 'done' } }),
      ev({ type: 'chunk', sessionId: 's', now: 4, streamSeq: 1, chunk: {
        type: 'plan_coverage', coverage: { ok: false, pending: [{ ...step, reason: 'TS2304' }] },
      } }),
    ])
    assert.equal(runs.s.status, 'partial')
    assert.equal(runs.s.steps[0].status, 'blocked')
    assert.equal(runs.s.steps[0].reason, 'TS2304')
  })

  it('stays hidden until a build signal and then follows edit_live', () => {
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'edit', message: 'Rename the button' } }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'progress', content: 'Reading the file' } }),
      ev({ type: 'chunk', sessionId: 's', now: 3, streamSeq: 1, chunk: { type: 'phase', phase: 'analyze' } }),
    ])
    assert.equal(runs.s.visible, false)
    assert.equal(runs.s.title, 'Rename the button')
    const shown = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'edit', message: 'Rename the button' } }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'phase', phase: 'code' } }),
      ev({ type: 'chunk', sessionId: 's', now: 3, streamSeq: 1, chunk: { type: 'edit_live', op: 'open', id: 'le_1_1', filename: 'Button.tsx', symbol: 'Button', mode: 'symbol', start_line: 4, original: 'const label = "Save"' } }),
      ev({ type: 'chunk', sessionId: 's', now: 4, streamSeq: 1, chunk: { type: 'edit_live', op: 'delta', id: 'le_1_1', field: 'new_code', text: 'const label = "Apply"' } }),
      ev({ type: 'chunk', sessionId: 's', now: 5, streamSeq: 1, chunk: { type: 'edit_live', op: 'close', id: 'le_1_1' } }),
      ev({ type: 'chunk', sessionId: 's', now: 6, streamSeq: 1, chunk: { type: 'edit_live', op: 'discard', id: 'missing' } }),
    ])
    assert.equal(shown.s.visible, true)
    assert.equal(shown.s.cards.length, 1)
    assert.equal(shown.s.cards[0].id, '1:le_1_1')
    assert.equal(shown.s.cards[0].status, 'done')
    assert.equal(shown.s.cards[0].live.newCode, 'const label = "Apply"')
    const cursor = stepCursor(shown.s)
    assert.equal(cursor.n, 2)
    assert.equal(cursor.label, 'Writing the change')
    const settled = reduceRuns({ s: shown.s }, ev({
      type: 'chunk', sessionId: 's', now: 7, streamSeq: 1, chunk: { type: 'smart_result' },
    }))
    const settledRun = runOf(settled, 's')
    assert.equal(cardsVisible(settledRun, settledRun.cards[0]), false)
    assert.equal(settledRun.status, 'working')
    const done = runOf(reduceRuns(settled, ev({ type: 'end', sessionId: 's', now: 8, streamSeq: 1, reason: 'done' })), 's')
    assert.equal(done.status, 'done')
    assert.equal(stepCursor(done).n, 3)
    assert.equal(stepCursor(done).total, 3)
  })

  it('ignores ask mode and namespaces cards per stream', () => {
    let runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'ask', message: 'why?' } }),
    ])
    assert.equal(runs.s, undefined)
    runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 4, meta: { kind: 'smart', mode: 'agent', message: 'do it' } }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 4, chunk: { type: 'task_plan', tasks: [{ id: 't1', title: 'One' }] } }),
      ev({ type: 'end', sessionId: 's', now: 3, streamSeq: 4, reason: 'done' }),
      ev({ type: 'start', sessionId: 's', now: 4, streamSeq: 5, meta: { kind: 'task', taskId: 't1' } }),
      ev({ type: 'start', sessionId: 's', now: 5, streamSeq: 6, meta: { kind: 'task', taskId: 't2' } }),
      ev({ type: 'chunk', sessionId: 's', now: 6, streamSeq: 5, chunk: { type: 'edit_live', op: 'open', id: 'le_1_1', filename: 'a.ts' } }),
      ev({ type: 'chunk', sessionId: 's', now: 7, streamSeq: 6, chunk: { type: 'edit_live', op: 'open', id: 'le_1_1', filename: 'b.ts' } }),
    ])
    assert.deepEqual(runs.s.cards.map((card: { id: string }) => card.id), ['5:le_1_1', '6:le_1_1'])
    assert.equal(runs.s.cards[0].stepId, 't1')
    assert.equal(runs.s.status, 'working')
  })

  it('tracks a multi-edit build, merged labels, and skipped steps', () => {
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'edit', message: 'Update the form' } }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'phase', phase: 'code' } }),
      ev({
        type: 'chunk', sessionId: 's', now: 3, streamSeq: 1,
        chunk: { type: 'build_steps', steps: [
          { id: 0, filename: 'Form.tsx', symbol: 'Form', merged: 2 },
          { id: 2, filename: 'Form.tsx', symbol: 'submit', merged: 1 },
        ] },
      }),
      ev({
        type: 'chunk', sessionId: 's', now: 4, streamSeq: 1,
        chunk: { type: 'plan_updated', tasks: [{ filename: 'Form.tsx', symbol: 'Form', title: 'Refresh the form' }] },
      }),
      ev({ type: 'chunk', sessionId: 's', now: 5, streamSeq: 1, chunk: { type: 'build_step', id: 0, status: 'running', kind: 'edit' } }),
      ev({ type: 'chunk', sessionId: 's', now: 6, streamSeq: 1, chunk: { type: 'progress', content: '⏳ Still editing Form... (15s)' } }),
      ev({
        type: 'chunk', sessionId: 's', now: 7, streamSeq: 1,
        chunk: {
          type: 'build_edit', id: 'b0', step: 0, filename: 'Form.tsx', symbol: 'Form', kind: 'edit',
          added: 1, removed: 1,
          hunks: [{ old_start: 3, new_start: 3, rows: [
            { t: 'del', o: 3, n: null, x: 'old' },
            { t: 'add', o: null, n: 3, x: 'new' },
          ] }],
        },
      }),
      ev({ type: 'chunk', sessionId: 's', now: 8, streamSeq: 1, chunk: { type: 'build_step', id: 0, status: 'done', kind: 'edit' } }),
    ])
    assert.equal(runs.s.kind, 'edit')
    assert.equal(runs.s.hasBuildSteps, true)
    assert.equal(runs.s.steps[0].label, 'Refresh the form +2 merged')
    assert.equal(runs.s.detail, 'Still editing Form... (15s)')
    assert.equal(stepCursor(runs.s).n, 2)
    assert.equal(stepCursor(runs.s).label, 'Edit submit')
    assert.equal(runs.s.cards[0].id, '1:b0:0')
    assert.equal(runs.s.cards[0].stepId, '0')
    assert.equal(runs.s.added, 1)
    const finished = runOf(reduceRuns({ s: runs.s }, ev({ type: 'end', sessionId: 's', now: 9, streamSeq: 1, reason: 'done' })), 's')
    assert.equal(finished.steps[1].status, 'skipped')
    assert.equal(finished.status, 'partial')
  })

  it('does not claim completion without coverage or rewrite unrelated steps', () => {
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 2, meta: { kind: 'plan', runId: 'pr' }, planTitle: 'Checkout plan' }),
      ev({
        type: 'chunk', sessionId: 's', now: 2, streamSeq: 2,
        chunk: { type: 'build_steps', steps: [{ id: 0, filename: 'a.py', symbol: 'run', merged: 1 }] },
      }),
      ev({ type: 'chunk', sessionId: 's', now: 3, streamSeq: 2, chunk: { type: 'build_step', id: 0, status: 'done', kind: 'create' } }),
      ev({ type: 'chunk', sessionId: 's', now: 4, streamSeq: 2, chunk: { type: 'plan_coverage', tasks: [{ id: 'other', status: 'blocked' }] } }),
    ])
    assert.equal(runs.s.kind, 'plan')
    assert.equal(runs.s.title, 'Checkout plan')
    assert.equal(runs.s.steps[0].status, 'done')
    assert.equal(runs.s.steps[0].kind, 'create')
    assert.equal(runs.s.steps[0].label, 'Create a.py')
    assert.equal(runs.s.status, 'partial')
  })

  it('keeps an agent run open across task streams until tasks_complete', () => {
    let runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'agent', message: 'Ship it' } }),
      ev({
        type: 'chunk', sessionId: 's', now: 2, streamSeq: 1,
        chunk: { type: 'task_plan', tasks: [
          { id: 'a', title: 'First' },
          { id: 'b', title: 'Second' },
          { id: 'c', title: 'Third' },
        ] },
      }),
      ev({ type: 'end', sessionId: 's', now: 3, streamSeq: 1, reason: 'done' }),
    ])
    assert.equal(runs.s.status, 'working')
    assert.equal(runs.s.visible, true)
    for (const [seq, id] of [[2, 'a'], [3, 'b'], [4, 'c']] as const) {
      runs = reduceRuns(runs, ev({ type: 'start', sessionId: 's', now: 10 + seq, streamSeq: seq, meta: { kind: 'task', taskId: id } }))
      runs = reduceRuns(runs, ev({ type: 'chunk', sessionId: 's', now: 11 + seq, streamSeq: seq, chunk: { type: 'task_start', id } }))
      runs = reduceRuns(runs, ev({ type: 'chunk', sessionId: 's', now: 12 + seq, streamSeq: seq, chunk: { type: 'task_done', id } }))
      runs = reduceRuns(runs, ev({ type: 'end', sessionId: 's', now: 13 + seq, streamSeq: seq, reason: 'done' }))
      if (id !== 'c') assert.equal(runs.s.status, 'working')
    }
    runs = reduceRuns(runs, ev({ type: 'chunk', sessionId: 's', now: 40, streamSeq: 4, chunk: { type: 'tasks_complete', status: 'done' } }))
    assert.equal(runs.s.status, 'done')
    assert.equal(runs.s.steps.every((step: { status: string }) => step.status === 'done'), true)
  })

  it('derives a server run from polled tasks and shows no cards', () => {
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'agent', message: 'Server' } }),
      ev({
        type: 'chunk', sessionId: 's', now: 2, streamSeq: 1,
        chunk: { type: 'task_plan', server_run: true, tasks: [{ id: 'a', title: 'A' }, { id: 'b', title: 'B' }] },
      }),
      ev({ type: 'chunk', sessionId: 's', now: 3, streamSeq: 1, chunk: { type: 'edit_live', op: 'open', id: 'le_1_1', filename: 'a.ts' } }),
    ])
    const view = withServerTasks(runs.s, [
      { id: 'a', title: 'A', status: 'done' },
      { id: 'b', title: 'B', status: 'running', progress: 'Editing B' },
    ])
    assert.equal(view.visible, true)
    assert.equal(view.status, 'working')
    assert.equal(view.steps[1].status, 'running')
    assert.equal(view.detail, 'Editing B')
    assert.equal(view.cards.length, 0)
    const done = withServerTasks(runs.s, [
      { id: 'a', title: 'A', status: 'done' },
      { id: 'b', title: 'B', status: 'blocked' },
    ])
    assert.equal(done.status, 'partial')
  })

  it('stops on abort and does not let a later done overwrite it', () => {
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'edit', message: 'Go' } }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'edit_start' } }),
      ev({ type: 'end', sessionId: 's', now: 3, streamSeq: 1, reason: 'aborted' }),
      ev({ type: 'end', sessionId: 's', now: 4, streamSeq: 1, reason: 'done' }),
    ])
    assert.equal(runs.s.status, 'stopped')
  })

  it('keeps two sessions apart and settles only the stream that finished', () => {
    const runs = fold([
      ev({ type: 'start', sessionId: 'a', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'edit', message: 'A' } }),
      ev({ type: 'start', sessionId: 'b', now: 1, streamSeq: 2, meta: { kind: 'smart', mode: 'edit', message: 'B' } }),
      ev({ type: 'chunk', sessionId: 'a', now: 2, streamSeq: 1, chunk: { type: 'edit_start' } }),
      ev({ type: 'chunk', sessionId: 'b', now: 2, streamSeq: 2, chunk: { type: 'phase', phase: 'code' } }),
      ev({ type: 'chunk', sessionId: 'a', now: 3, streamSeq: 1, chunk: { type: 'edit_live', op: 'open', id: 'le_1_1', filename: 'a.ts' } }),
      ev({ type: 'chunk', sessionId: 'b', now: 3, streamSeq: 2, chunk: { type: 'edit_live', op: 'open', id: 'le_1_1', filename: 'b.ts' } }),
      ev({ type: 'chunk', sessionId: 'a', now: 4, streamSeq: 1, chunk: { type: 'smart_result' } }),
    ])
    assert.equal(cardsVisible(runs.a, runs.a.cards[0]), false)
    assert.equal(cardsVisible(runs.b, runs.b.cards[0]), true)
    assert.equal(runs.a.title, 'A')
    assert.equal(runs.b.title, 'B')
  })

  it('keeps supervisor progress through noisy file attempts and final review', () => {
    const start = ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'plan', runId: 'r' } })
    const send = (chunk: Record<string, unknown>) => ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk })
    const progress = (content: string) => send({ type: 'progress', build_file: true, content })
    const first = 'File 1/3 · a.py · attempt 1 · preparing edits'
    const retry = 'File 1/3 · a.py · attempt 2 · preparing edits'
    const final = 'Final review · 3 saved files against 5 steps · 10s'
    const events = [start, progress(first)]
    assert.equal(fold(events).s.visible, true)
    events.push(send({ type: 'edit_live', op: 'open', id: 'le_1_1' }), send({ type: 'smart_result' }),
      progress(retry), send({ type: 'plan_updated', phase: 'implementing' }),
      send({ type: 'build_segment', segment: 2 }), send({ type: 'edit_live', op: 'open', id: 'le_1_1' }),
      send({ type: 'build_steps', steps: [{ id: 0, filename: 'a.py' }] }), send({ type: 'progress', content: 'Reading context' }))
    const mid = fold(events).s
    assert.equal(mid.fileProgress, retry)
    assert.equal(mid.startedAt, 1)
    assert.equal(mid.cards.length, 1)
    assert.equal(cardsVisible(mid, mid.cards[0]), true)
    events.push(progress(final), send({ type: 'thinking_start' }), send({ type: 'task_progress', content: 'Working' }))
    assert.equal(fold(events).s.fileProgress, final)
    for (const terminal of [send({ type: 'plan_coverage', coverage: { ok: true } }), send({ type: 'error' }),
      send({ type: 'plan_failed' }), ev({ type: 'end', reason: 'aborted', sessionId: 's', now: 4, streamSeq: 1 }),
      ev({ type: 'end', reason: 'done', sessionId: 's', now: 4, streamSeq: 1 })]) {
      assert.equal(fold([...events, terminal, progress(first)]).s.fileProgress, undefined)
    }
    assert.equal(fold([...events, send({ type: 'done' })]).s.fileProgress, undefined)
  })

  it('build_segment retires local steps without finalizing the run', () => {
    const mid = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'plan', runId: 'r' }, planTitle: 'Plan' }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'build_steps', steps: [{ id: 0, filename: 'a.py', symbol: 'run', merged: 1 }] } }),
      ev({ type: 'chunk', sessionId: 's', now: 3, streamSeq: 1, chunk: { type: 'build_segment', segment: 2, remaining: 4 } }),
    ])
    assert.match(mid.s.detail, /file attempt/)
    assert.deepEqual(mid.s.steps, [])
    assert.notEqual(mid.s.status, 'done')
    assert.notEqual(mid.s.status, 'failed')
  })

  it('records plan failure and a visible stream error', () => {
    const failed = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'plan', runId: 'r' }, planTitle: 'Plan' }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'build_steps', steps: [{ id: 0, filename: 'a.py', symbol: 'run', merged: 1 }] } }),
      ev({ type: 'chunk', sessionId: 's', now: 3, streamSeq: 1, chunk: { type: 'plan_failed', reason: 'coverage' } }),
    ])
    assert.equal(failed.s.status, 'failed')
    assert.equal(failed.s.error, 'coverage')
    const errored = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'edit', message: 'Go' } }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'edit_start' } }),
      ev({ type: 'chunk', sessionId: 's', now: 3, streamSeq: 1, chunk: { type: 'error', content: 'model down' } }),
    ])
    assert.equal(errored.s.status, 'failed')
    assert.equal(errored.s.error, 'model down')
  })

  it('ignores chunks from a stream that a newer run replaced', () => {
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'edit', message: 'First' } }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'edit_start' } }),
      ev({ type: 'start', sessionId: 's', now: 3, streamSeq: 2, meta: { kind: 'smart', mode: 'edit', message: 'Second' } }),
      ev({ type: 'chunk', sessionId: 's', now: 4, streamSeq: 1, chunk: { type: 'edit_live', op: 'open', id: 'le_1_1', filename: 'stale.ts' } }),
      ev({ type: 'chunk', sessionId: 's', now: 5, streamSeq: 2, chunk: { type: 'edit_live', op: 'open', id: 'le_1_1', filename: 'fresh.ts' } }),
      ev({ type: 'chunk', sessionId: 's', now: 6, streamSeq: 2, chunk: { type: 'plan_coverage' } }),
      ev({ type: 'chunk', sessionId: 's', now: 7, streamSeq: 2, chunk: { type: 'smart_result' } }),
    ])
    assert.equal(runs.s.title, 'Second')
    assert.equal(runs.s.cards.length, 1)
    assert.equal(runs.s.cards[0].filename, 'fresh.ts')
    assert.equal(cardsVisible(runs.s, runs.s.cards[0]), false)
  })

  it('replaces a plan step live card with the finished diff once', () => {
    const hunk = {
      old_start: 4, new_start: 4,
      rows: [
        { t: 'del', o: 4, n: null, x: 'return 1' },
        { t: 'add', o: null, n: 4, x: 'return 2' },
      ],
    }
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'plan', runId: 'r' }, planTitle: 'Plan' }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'build_steps', steps: [{ id: 2, filename: 'a.py', symbol: 'run', merged: 1 }] } }),
      ev({ type: 'chunk', sessionId: 's', now: 3, streamSeq: 1, chunk: { type: 'edit_live', op: 'open', id: 'le_1_0', step: 2, filename: 'a.py', symbol: 'run', mode: 'snippet' } }),
      ev({ type: 'chunk', sessionId: 's', now: 4, streamSeq: 1, chunk: { type: 'edit_live', op: 'delta', id: 'le_1_0', field: 'new_code', text: 'return 2' } }),
      ev({ type: 'chunk', sessionId: 's', now: 5, streamSeq: 1, chunk: { type: 'edit_live', op: 'close', id: 'le_1_0', mode: 'snippet' } }),
      ev({
        type: 'chunk', sessionId: 's', now: 6, streamSeq: 1,
        chunk: {
          type: 'build_edit', id: 'b2', step: 2, filename: 'a.py', symbol: 'run', kind: 'edit',
          added: 1, removed: 1, hunks: [hunk],
        },
      }),
    ])
    assert.equal(runs.s.cards.length, 1)
    assert.equal(runs.s.cards[0].id, '1:b2:0')
    assert.equal(runs.s.cards[0].planStep, '2')
    assert.equal(runs.s.cards[0].stepId, '2')
    assert.equal(runs.s.cards[0].hunks[0].rows[1].x, 'return 2')
    assert.equal(runs.s.added, 1)
    assert.equal(runs.s.removed, 1)
  })

  it('keeps one card when a discarded step still receives a diff', () => {
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'plan', runId: 'r' }, planTitle: 'Plan' }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'edit_live', op: 'open', id: 'le_1_0', step: 2, filename: 'a.py' } }),
      ev({ type: 'chunk', sessionId: 's', now: 3, streamSeq: 1, chunk: { type: 'edit_live', op: 'discard', id: 'le_1_0', reason: 'retry' } }),
      ev({
        type: 'chunk', sessionId: 's', now: 4, streamSeq: 1,
        chunk: {
          type: 'build_edit', id: 'b2', step: 2, filename: 'a.py', symbol: 'run', kind: 'edit', added: 1, removed: 0,
          hunks: [{ old_start: 1, new_start: 1, rows: [{ t: 'add', o: null, n: 1, x: 'x' }] }],
        },
      }),
    ])
    assert.equal(runs.s.cards.length, 1)
    assert.equal(runs.s.cards[0].status, 'done')
    assert.equal(runs.s.added, 1)
  })

  it('does not let the same step number collide across streams', () => {
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'agent', message: 'do it' } }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'task_plan', tasks: [{ id: 't1', title: 'One' }] } }),
      ev({ type: 'end', sessionId: 's', now: 3, streamSeq: 1, reason: 'done' }),
      ev({ type: 'start', sessionId: 's', now: 4, streamSeq: 5, meta: { kind: 'task', taskId: 't1' } }),
      ev({ type: 'start', sessionId: 's', now: 5, streamSeq: 6, meta: { kind: 'task', taskId: 't2' } }),
      ev({ type: 'chunk', sessionId: 's', now: 6, streamSeq: 5, chunk: { type: 'edit_live', op: 'open', id: 'le_1_0', step: 2, filename: 'a.py' } }),
      ev({ type: 'chunk', sessionId: 's', now: 7, streamSeq: 5, chunk: { type: 'edit_live', op: 'close', id: 'le_1_0' } }),
      ev({ type: 'chunk', sessionId: 's', now: 8, streamSeq: 6, chunk: { type: 'edit_live', op: 'open', id: 'le_1_0', step: 2, filename: 'b.py' } }),
      ev({
        type: 'chunk', sessionId: 's', now: 9, streamSeq: 6,
        chunk: {
          type: 'build_edit', id: 'b2', step: 2, task_id: 't2', filename: 'b.py', symbol: 'b', kind: 'edit', added: 1, removed: 0,
          hunks: [{ old_start: 1, new_start: 1, rows: [{ t: 'add', o: null, n: 1, x: 'y' }] }],
        },
      }),
    ])
    assert.equal(runs.s.cards.length, 2)
    assert.equal(runs.s.cards[0].filename, 'a.py')
    assert.equal(runs.s.cards[0].planStep, '2')
    assert.equal(runs.s.cards[1].filename, 'b.py')
    assert.equal(runs.s.cards[1].stepId, 't2')
  })

  it('uses the plan step as the card step when the stream has no task', () => {
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'plan', runId: 'r' }, planTitle: 'Plan' }),
      ev({ type: 'chunk', sessionId: 's', now: 2, streamSeq: 1, chunk: { type: 'edit_live', op: 'open', id: 'le_1_0', step: 3, filename: 'c.py', symbol: 'go' } }),
    ])
    assert.equal(runs.s.cards[0].stepId, '3')
    assert.equal(runs.s.cards[0].planStep, '3')
  })

  it('drops a run when the user dismisses it', () => {
    const runs = fold([
      ev({ type: 'start', sessionId: 's', now: 1, streamSeq: 1, meta: { kind: 'smart', mode: 'edit', message: 'Go' } }),
      ev({ type: 'dismiss', sessionId: 's', now: 2 }),
    ])
    assert.equal(runs.s, null)
  })
})
