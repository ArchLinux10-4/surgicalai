import assert from 'node:assert/strict'
import test from 'node:test'
import { answerTo, clearPending, normalizeOrigin, setPending, shouldShowQuestions } from './pendingQuestions.ts'

const q = [{ id: 'q1', question: 'Which?', options: [{ label: 'A' }, { label: 'B' }] }]

test('questions are stored and cleared per session', () => {
  let map = setPending({}, 's1', { questions: q, origin: 'build', decisionId: 'd1', runId: 'r1' })
  map = setPending(map, 's2', { questions: q, origin: 'plan' })
  assert.deepEqual(Object.keys(map).sort(), ['s1', 's2'])
  map = clearPending(map, 's1')
  assert.deepEqual(Object.keys(map), ['s2'])
  assert.equal(clearPending(map, 'missing'), map)
})

test('empty questions or session are ignored', () => {
  const map = {}
  assert.equal(setPending(map, '', { questions: q, origin: 'plan' }), map)
  assert.equal(setPending(map, 's', { questions: [], origin: 'plan' }), map)
})

test('origin decides where the card shows', () => {
  const plan = { questions: q, origin: 'plan' as const }
  const edit = { questions: q, origin: 'edit' as const }
  assert.equal(shouldShowQuestions(plan, 'plan', false), true)
  assert.equal(shouldShowQuestions(plan, 'edit', false), false)
  assert.equal(shouldShowQuestions(edit, 'edit', false), true)
  assert.equal(shouldShowQuestions(edit, 'plan', false), true)
  assert.equal(shouldShowQuestions(edit, 'edit', true), false)
  assert.equal(shouldShowQuestions(null, 'edit', false), false)
})

test('only build questions carry an answer target', () => {
  assert.deepEqual(answerTo({ questions: q, origin: 'build', decisionId: 'd', runId: 'r' }), { decisionId: 'd', runId: 'r' })
  assert.equal(answerTo({ questions: q, origin: 'edit' }), undefined)
  assert.equal(answerTo({ questions: q, origin: 'build' }), undefined)
  assert.equal(normalizeOrigin('build'), 'build')
  assert.equal(normalizeOrigin('x'), 'plan')
})

import { activeEntry, entryFromMessage } from './pendingQuestions.ts'

const norm = (raw: unknown) => (Array.isArray(raw) ? (raw as any[]) : null)

test('a reloaded Build pause rebuilds the card with its decision id', () => {
  const e = entryFromMessage({ role: 'assistant', _plan_questions: q, _build_pause: { status: 'open', decision_id: 'd1', run_id: 'r1' } }, norm)
  assert.deepEqual([e?.origin, e?.decisionId, e?.runId], ['build', 'd1', 'r1'])
})

test('an answered pause and a user message produce no card', () => {
  assert.equal(entryFromMessage({ role: 'assistant', _plan_questions: q, _build_pause: { status: 'answered', decision_id: 'd1' } }, norm), null)
  assert.equal(entryFromMessage({ role: 'user', _plan_questions: q }, norm), null)
})

test('saved edit and plan questions keep their origin; the live entry wins per session', () => {
  assert.equal(entryFromMessage({ role: 'assistant', _plan_questions: q, _question_origin: 'edit' }, norm)?.origin, 'edit')
  assert.equal(entryFromMessage({ role: 'assistant', _plan_questions: q }, norm)?.origin, 'plan')
  const live = { s1: { questions: q as any, origin: 'build' as const } }
  assert.equal(activeEntry(live, 's1', null, norm)?.origin, 'build')
  assert.equal(activeEntry(live, 's2', null, norm), null) // another chat never sees s1's card
})
