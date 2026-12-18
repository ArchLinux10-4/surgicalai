/**
 * Run from frontend/: node --experimental-strip-types --test src/lib/toolActivity.test.ts
 */
import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  applyToolEvent, deriveStage, finalizeTrail, hydrateToolRows, planHitsFromRows,
  stopRunning, summarizeTrail, turnWallMs,
} from './toolActivity.ts'
import type { ToolActivityEvent, ToolRow } from '../types/index.ts'

function row(partial: Partial<ToolRow> & Pick<ToolRow, 'id'>): ToolRow {
  return {
    kind: 'search',
    label: 'Searching the code',
    doneLabel: 'Searched the code',
    status: 'running',
    startedAt: 1_000,
    ...partial,
  }
}

function event(partial: Partial<ToolActivityEvent> & Pick<ToolActivityEvent, 'id' | 'phase'>): ToolActivityEvent {
  return { type: 'tool_activity', ...partial }
}

describe('applyToolEvent', () => {
  it('counts browser, spreadsheet and output calls live and on reload without counting phases', () => {
    let rows: ToolRow[] = []
    for (const kind of ['browser', 'sheet', 'proposal', 'plan_output', 'diagram', 'blocker', 'edit', 'qa', 'step'] as const) {
      const start = event({ id: kind, kind, phase: 'start', label: kind })
      rows = applyToolEvent(rows, start, 1)
      rows = applyToolEvent(rows, start, 2)
      rows = applyToolEvent(rows, event({ id: kind, phase: 'end', ok: kind !== 'browser' }), 3)
    }
    assert.equal(summarizeTrail(rows), 'Used 6 tools')
    assert.equal(summarizeTrail(hydrateToolRows(finalizeTrail(rows))), 'Used 6 tools')
    assert.equal(rows[0].status, 'failed')
  })
  it('ignores a duplicate start and an end or update for an unknown id', () => {
    const start = event({ id: 't1', phase: 'start', kind: 'search', label: 'Searching the code' })
    const once = applyToolEvent([], start, 5_000)
    const twice = applyToolEvent(once, start, 6_000)
    assert.equal(twice, once)
    assert.equal(twice.length, 1)

    const end = applyToolEvent(once, event({ id: 'missing', phase: 'end', ok: false }), 7_000)
    const update = applyToolEvent(once, event({ id: 'missing', phase: 'update', status: 'waiting' }), 7_000)
    assert.equal(end, once)
    assert.equal(update, once)
    assert.doesNotThrow(() => applyToolEvent(once, event({ id: '', phase: 'end' }), 1))
    assert.doesNotThrow(() => applyToolEvent(once, { type: 'tool_activity', id: 't1', phase: 'nope' } as unknown as ToolActivityEvent, 1))
  })
})

describe('stopRunning', () => {
  it('stops running and waiting rows and leaves finished rows untouched', () => {
    const done = row({ id: 'done', status: 'done', ms: 10 })
    const running = row({ id: 'run', status: 'running' })
    const waiting = row({ id: 'wait', status: 'waiting' })
    const next = stopRunning([done, running, waiting], 4_000)
    assert.equal(next[0], done)
    assert.equal(next[1].status, 'stopped')
    assert.equal(next[2].status, 'stopped')
    assert.equal(next[1].ms, 3_000)
  })
})

describe('deriveStage', () => {
  it('prefers approval, then the running tool, and never falls back to Thinking while work is visible', () => {
    const running = row({ id: 'run', status: 'running', label: 'Reading files', target: 'a.py' })
    const waiting = row({ id: 'wait', status: 'waiting' })
    assert.equal(
      deriveStage({ rows: [running], isThinking: true, content: 'hello' }).label,
      'Reading files · a.py',
    )
    assert.equal(
      deriveStage({ rows: [running, waiting], content: 'hello' }).label,
      'Waiting for your approval',
    )
    assert.notEqual(deriveStage({ rows: [running] }).label, 'Thinking')
    assert.equal(deriveStage({ rows: [], content: 'Hello' }).label, 'Writing the reply')
    assert.notEqual(deriveStage({ rows: [], content: 'Hello' }).label, 'Thinking')
  })
})

describe('summarizeTrail', () => {
  it('excludes phase rows, handles one tool versus many, and never yields NaN', () => {
    const search = row({ id: 's', status: 'done', ms: 20_000 })
    const file = row({ id: 'f', kind: 'file', label: 'Reading files', doneLabel: 'Read files', status: 'done', ms: 4_000 })
    const qa = row({ id: 'q', kind: 'qa', label: 'Running QA', doneLabel: 'Ran QA', status: 'done', ms: 1_000 })
    assert.equal(summarizeTrail([search, qa]), 'Used 1 tool · 21s')
    assert.equal(summarizeTrail([search, file]), 'Used 2 tools · 24s')
    assert.equal(summarizeTrail([qa]), 'Finished in 1.0s')
    const missing = row({ id: 'm', status: 'done', startedAt: 0, ms: undefined })
    const text = summarizeTrail([missing])
    assert.equal(text, 'Used 1 tool')
    assert.equal(text.includes('NaN'), false)
  })

  it('uses the turn wall clock when tool timestamps only cover the last moment', () => {
    const short = row({ id: 's', status: 'done', ms: 500, startedAt: 1_000, endedAt: 1_500 })
    assert.equal(summarizeTrail([short]), 'Used 1 tool · 0.5s')
    assert.equal(summarizeTrail([short], 99_000), 'Used 1 tool · 1m 39s')
    assert.equal(turnWallMs('1970-01-01T00:01:40.000Z', [{ startedAt: 1_000 }]), 99_000)
  })
})

const P1 = '11111111-2222-4333-8444-555555555555'
const P2 = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'

describe('plan hits', () => {
  it('an end event stores clean hits and drops forged ones', () => {
    const started = applyToolEvent([], event({ id: 'p1', phase: 'start', kind: 'plans', label: 'Searching your plans' }), 1_000)
    assert.equal(started[0].kind, 'plans')
    const ended = applyToolEvent(started, event({
      id: 'p1', phase: 'end', ok: true,
      plans: [
        { id: P1, title: 'Billing\nretries', meta: 'chat "Billing"' },
        { id: '../etc/passwd', title: 'bad' },
        { id: P1, title: 'dup' },
      ],
    }), 2_000)
    assert.deepEqual(ended[0].plans, [{ id: P1, title: 'Billing retries', meta: 'chat "Billing"' }])
  })

  it('an end event without plans keeps what the row had', () => {
    const rows = [row({ id: 'p1', kind: 'plans', plans: [{ id: P1, title: 'T' }] })]
    const ended = applyToolEvent(rows, event({ id: 'p1', phase: 'end', ok: true }), 2_000)
    assert.deepEqual(ended[0].plans, [{ id: P1, title: 'T' }])
  })

  it('finalizeTrail and hydrateToolRows keep hits through save and reload', () => {
    const live = [row({ id: 'p1', kind: 'plans', status: 'done', plans: [{ id: P1, title: 'T', meta: 'm' }] })]
    const saved = finalizeTrail(live)
    assert.deepEqual(saved[0].plans, [{ id: P1, title: 'T', meta: 'm' }])
    const back = hydrateToolRows(JSON.parse(JSON.stringify(saved)))
    assert.deepEqual(back[0].plans, [{ id: P1, title: 'T', meta: 'm' }])
    assert.equal(back[0].kind, 'plans')
    const forged = hydrateToolRows([{ id: 'x', kind: 'plans', plans: [{ id: 'nope', title: 'x' }] }])
    assert.equal(forged[0].plans, undefined)
  })

  it('planHitsFromRows is newest first, deduped, skips failed rows and ids the reply already links', () => {
    const rows = [
      row({ id: 'a', kind: 'plans', status: 'done', plans: [{ id: P1, title: 'Old' }] }),
      row({ id: 'b', kind: 'plans', status: 'done', plans: [{ id: P2, title: 'New' }, { id: P1, title: 'Old again' }] }),
      row({ id: 'c', kind: 'plans', status: 'failed', plans: [{ id: 'cccccccc-bbbb-4ccc-8ddd-eeeeeeeeeeee', title: 'Failed' }] }),
      row({ id: 'd', kind: 'search', status: 'done' }),
    ]
    assert.deepEqual(planHitsFromRows(rows).map(h => h.title), ['New', 'Old again'])
    assert.deepEqual(planHitsFromRows(rows, `See [New](#plan/${P2.toUpperCase()})`).map(h => h.id), [P1])
    assert.deepEqual(planHitsFromRows(undefined), [])
  })

  it('a long run keeps every call, including plans', () => {
    let rows: ToolRow[] = []
    for (let i = 0; i < 60; i += 1) {
      rows = applyToolEvent(rows, event({ id: `r${i}`, phase: 'start', kind: i === 20 ? 'plans' : 'search', label: 'x' }), 1_000 + i)
      rows = applyToolEvent(rows, event({ id: `r${i}`, phase: 'end', ok: true, plans: i === 20 ? [{ id: P1, title: 'T' }] : undefined }), 2_000 + i)
    }
    assert.equal(rows.length, 60)
    assert.ok(rows.some(r => r.plans?.length))
    assert.match(summarizeTrail(hydrateToolRows(finalizeTrail(rows))), /^Used 60 tools/)
  })
})
