import test from 'node:test'
import assert from 'node:assert/strict'
import {
  MAX_OPEN_PLAN_TABS,
  closePlan,
  openPlan,
  parsePlanTabs,
  sanitize,
  serialize,
  type PlanTabState,
} from './planTabs.ts'

const empty: PlanTabState = { ids: [], activeId: null }

test('opens until the cap, then refuses a new id', () => {
  let state = empty
  for (let i = 0; i < MAX_OPEN_PLAN_TABS; i++) {
    const next = openPlan(state, `p${i}`)
    assert.equal(next.result, 'opened')
    state = next.state
  }
  assert.equal(state.ids.length, 5)
  assert.equal(state.activeId, 'p4')
  const full = openPlan(state, 'p5')
  assert.equal(full.result, 'full')
  assert.deepEqual(full.state, state)
})

test('opening an id that is already open activates it', () => {
  const state = openPlan(openPlan(empty, 'a').state, 'b').state
  const again = openPlan(state, 'a')
  assert.equal(again.result, 'activated')
  assert.deepEqual(again.state.ids, ['a', 'b'])
  assert.equal(again.state.activeId, 'a')
})

test('activate false adds the tab without stealing the view', () => {
  const state = openPlan(empty, 'a').state
  const next = openPlan(state, 'b', { activate: false })
  assert.equal(next.result, 'opened')
  assert.equal(next.state.activeId, 'a')
  assert.deepEqual(next.state.ids, ['a', 'b'])
})

test('closing the active tab selects the right neighbor, then the left', () => {
  let state = empty
  for (const id of ['a', 'b', 'c']) state = openPlan(state, id).state
  const closed = closePlan(state, 'b')
  assert.deepEqual(closed.ids, ['a', 'c'])
  assert.equal(closed.activeId, 'c')
  const last = closePlan(closePlan(closed, 'c'), 'a')
  assert.deepEqual(last, empty)
})

test('closing a side tab leaves the active tab alone', () => {
  const state = openPlan(openPlan(empty, 'a').state, 'b').state
  const closed = closePlan(state, 'a')
  assert.deepEqual(closed.ids, ['b'])
  assert.equal(closed.activeId, 'b')
})

test('sanitize drops ids the server rejected and clears a dead active tab', () => {
  const state: PlanTabState = { ids: ['a', 'gone', 'b'], activeId: 'gone' }
  assert.deepEqual(sanitize(state, ['b', 'a']), { ids: ['a', 'b'], activeId: null })
})

test('parse tolerates garbage and enforces the cap', () => {
  assert.deepEqual(parsePlanTabs('not json'), empty)
  assert.deepEqual(parsePlanTabs(null), empty)
  const ids = ['1', '2', '3', '4', '5', '6']
  const parsed = parsePlanTabs(JSON.stringify({ ids, activeId: '6' }))
  assert.deepEqual(parsed.ids, ['1', '2', '3', '4', '5'])
  assert.equal(parsed.activeId, null)
  const round = parsePlanTabs(serialize({ ids: ['a', 'b'], activeId: 'b' }))
  assert.deepEqual(round, { ids: ['a', 'b'], activeId: 'b' })
})
