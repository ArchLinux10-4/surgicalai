import test from 'node:test'
import assert from 'node:assert/strict'
import {
  isPlanViewActive,
  planTabAfterSessionSwitch,
  reduceSidebarPlan,
  showBuildLiveStack,
  type SidebarPlanState,
} from './planView.ts'

const idle: SidebarPlanState = { autoCollapsed: false }

test('plan view is the active plan tab unless the browser is open', () => {
  assert.equal(isPlanViewActive({ browserOpen: false, planTabs: { activeId: 'p' } }), true)
  assert.equal(isPlanViewActive({ browserOpen: true, hosted: false, planTabs: { activeId: 'p' } }), false)
  assert.equal(isPlanViewActive({ browserOpen: true, hosted: true, planTabs: { activeId: 'p' } }), true)
  assert.equal(isPlanViewActive({ browserOpen: false, planTabs: { activeId: null } }), false)
})

test('session switch keeps the plan tab only for that plan chat', () => {
  const tabs = { ids: ['p'], activeId: 'p' }
  const meta = { p: { sessionId: 's1', orphaned: false } }
  assert.equal(planTabAfterSessionSwitch(tabs, meta, 's1').activeId, 'p')
  assert.equal(planTabAfterSessionSwitch(tabs, meta, 's2').activeId, null)
  assert.equal(planTabAfterSessionSwitch(tabs, { p: { sessionId: 's1', orphaned: true } }, 's1').activeId, null)
  assert.equal(planTabAfterSessionSwitch(tabs, meta, null).activeId, null)
})

test('entering plan view collapses a pinned sidebar without persisting', () => {
  const next = reduceSidebarPlan(idle, { type: 'plan-enter', pinned: true })
  assert.equal(next.setPinned, false)
  assert.equal(next.persist, false)
  assert.equal(next.state.autoCollapsed, true)
})

test('entering plan view leaves an already collapsed sidebar alone', () => {
  const next = reduceSidebarPlan(idle, { type: 'plan-enter', pinned: false })
  assert.equal(next.setPinned, null)
  assert.equal(next.state.autoCollapsed, false)
})

test('leaving plan view restores only an auto-collapsed sidebar', () => {
  const collapsed = reduceSidebarPlan(idle, { type: 'plan-enter', pinned: true }).state
  const back = reduceSidebarPlan(collapsed, { type: 'plan-leave' })
  assert.equal(back.setPinned, true)
  assert.equal(back.persist, true)
  assert.equal(back.state.autoCollapsed, false)
  const untouched = reduceSidebarPlan(idle, { type: 'plan-leave' })
  assert.equal(untouched.setPinned, null)
})

test('a manual pin change while in plan view cancels restore', () => {
  const collapsed = reduceSidebarPlan(idle, { type: 'plan-enter', pinned: true }).state
  const user = reduceSidebarPlan(collapsed, { type: 'user-pin-change', planView: true })
  assert.equal(user.setPinned, null)
  assert.equal(user.state.autoCollapsed, false)
  const leave = reduceSidebarPlan(user.state, { type: 'plan-leave' })
  assert.equal(leave.setPinned, null)
})

test('plan view shows the build cards when no chat turn drives the timeline', () => {
  assert.equal(showBuildLiveStack('chat', false), true)
  assert.equal(showBuildLiveStack('chat', true), true)
  // Plan Build button: nothing is streaming in chat, cards must still show.
  assert.equal(showBuildLiveStack('plan', false), true)
  // A chat turn in plan view already renders the cards inside AgentTimeline.
  assert.equal(showBuildLiveStack('plan', true), false)
})
