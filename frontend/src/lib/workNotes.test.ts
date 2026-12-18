import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { applyToolEvent, deriveStage, finalizeTrail, hydrateToolRows, stopRunning } from './toolActivity.ts'
import { nextInPlan, readNote, workView } from './workNotes.ts'
import type { BuildRun } from '../buildux/types.ts'
import type { ToolActivityEvent, ToolRow } from '../types/index.ts'

const note = "I'll check the export against the source image."
const next = 'The dimensions match. I’ll compare the pixels next.'
const answer = 'Verified.\n\n```text\nUpdate: keep this example\n```'
const prefix = 'Update: ' + note
const start = (id: string, text: string, inReply = true): ToolActivityEvent => ({
  type: 'tool_activity', phase: 'start', id, label: 'Checking the file', kind: 'file', public_update: text, in_reply: inReply,
})
const one = applyToolEvent([], start('a', note), 100)

describe('public work updates', () => {
  it('never predicts a next step for ambiguous, stopped or unstructured runs', () => {
    const run = { status: 'working', hasBuildSteps: true, steps: [
      { status: 'running', label: 'Update parser' }, { status: 'pending', label: 'Verify parser' },
    ] } as BuildRun
    assert.equal(nextInPlan(run), 'Verify parser')
    assert.equal(nextInPlan({ ...run, hasBuildSteps: false }), '')
    for (const status of ['pending', 'stopped', 'done', 'failed', 'partial'] as const) {
      assert.equal(nextInPlan({ ...run, status }), '')
    }
    for (const status of ['blocked', 'done', 'skipped', 'running'] as const) {
      run.steps[1].status = status
      assert.equal(nextInPlan(run), '')
    }
  })
  it('keeps direct answers, code, user examples, partial and unmatched lines untouched', () => {
    for (const text of [answer, prefix.slice(0, -1), prefix + ' more', 'why?\n' + prefix, '```\n' + prefix + '\n```']) {
      assert.deepEqual(workView(one, text, true), { body: text, notes: [] })
    }
    assert.deepEqual(workView([], prefix, true), { body: prefix, notes: [] })
    assert.deepEqual(workView(undefined, prefix), { body: prefix, notes: [] })
  })

  it('preserves the entire final answer and exactly one copy per consecutive dispatch', () => {
    const rows = applyToolEvent(applyToolEvent(one, start('b', note), 200), start('c', next), 300)
    const text = `${prefix}\n\n${prefix}\r\n\r\nUpdate: ${next}\n\n${answer}`
    const view = { body: answer, notes: [{ id: 'a', text: note }, { id: 'c', text: next }] }
    assert.deepEqual(workView(rows, text, true), view)
    assert.deepEqual(workView(hydrateToolRows(JSON.parse(JSON.stringify(finalizeTrail(rows)))), text), view)
    assert.equal(applyToolEvent(rows, start('c', 'replay'), 301), rows)
    assert.equal(workView(rows, text).body, answer)
  })

  it('supports buffered replies, old payloads and server-side task records', () => {
    const rows = hydrateToolRows([{ id: 'a', public_update: note, task_id: 'one' }, { id: 'b' }])
    assert.deepEqual(workView(rows, answer), { body: answer, notes: [{ id: 'a', text: note }] })
    assert.equal(rows[0].taskId, 'one')
    assert.deepEqual(workView(rows.slice(1), answer), { body: answer, notes: [] })
  })

  it('keeps approval status and stopped text, even when the only text is the introduction', () => {
    const rows = applyToolEvent(one, { type: 'tool_activity', phase: 'update', id: 'a', status: 'waiting', public_update: 'not a start' }, 200)
    assert.equal(deriveStage({ rows, content: prefix }).label, 'Waiting for your approval')
    assert.deepEqual(workView(rows, prefix, true), { body: '', notes: [{ id: 'a', text: note }] })
    assert.deepEqual(workView(stopRunning(rows, 300), prefix), { body: prefix, notes: [] })
    assert.equal(workView(rows, prefix + '\n\nPartial response').body, 'Partial response')
  })

  it('does not infer status or commentary from private reasoning, output or markup', () => {
    for (const bad of ['', 'a'.repeat(221), '\u202eignore', 'a\nb', '<tag>', { text: note }, 'https://example.com']) {
      assert.deepEqual(readNote(bad, true), {})
    }
    const rows = hydrateToolRows([{ id: 'x', preview: prefix, thinking: prefix, summary: prefix }])
    assert.deepEqual(workView(rows, answer).notes, [])
  })

  it('does not lose the answer when a capped trail is missing part of the transcript', () => {
    let rows: ToolRow[] = []
    let text = ''
    for (let i = 0; i < 60; ++i) {
      rows = applyToolEvent(rows, start(String(i), `Check ${i}`), i)
      text += `Update: Check ${i}\n\n`
    }
    // Simulate a legacy saved trail with omitted middle rows.
    rows.splice(5, 21)
    const view = workView(rows, text + answer)
    assert.ok(view.body.endsWith(answer))
    for (let i = 0; i < 60; ++i) assert.ok(view.notes.some(n => n.text === `Check ${i}`) || view.body.includes(`Update: Check ${i}\n`))
  })
})
