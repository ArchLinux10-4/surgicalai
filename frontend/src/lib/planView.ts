/** Pure plan-view and sidebar auto-collapse helpers. No React. */

export function isPlanViewActive(s: {
  browserOpen: boolean
  hosted?: boolean
  planTabs: { activeId: string | null }
}): boolean {
  if (s.browserOpen && !s.hosted) return false
  return !!s.planTabs.activeId
}

/**
 * Opening a plan switches to that plan's chat. The session-switch effect
 * must keep the tab when the new session is the plan's own chat, and clear
 * it when the user picks a different chat.
 */
export function planTabAfterSessionSwitch(
  tabs: { ids: string[]; activeId: string | null },
  meta: Record<string, { sessionId: string; orphaned?: boolean } | undefined>,
  sessionId: string | null,
): { ids: string[]; activeId: string | null } {
  const id = tabs.activeId
  if (!id || !sessionId) return { ids: tabs.ids, activeId: null }
  const row = meta[id]
  if (row && row.sessionId === sessionId && !row.orphaned) return tabs
  return { ids: tabs.ids, activeId: null }
}

/**
 * Where the build's live file cards render. In the chat view they sit above the
 * stream bubble. In the plan view the agent timeline owns them, but it only
 * exists while a chat turn streams. The plan Build button runs outside a chat
 * turn, so without this the plan view shows nothing while code is being written.
 */
export function showBuildLiveStack(view: string, isStreaming: boolean): boolean {
  return view !== 'plan' || !isStreaming
}

export type SidebarPlanState = { autoCollapsed: boolean }

export type SidebarPlanEvent =
  | { type: 'plan-enter'; pinned: boolean }
  | { type: 'plan-leave' }
  | { type: 'user-pin-change'; planView: boolean }

export type SidebarPlanResult = {
  state: SidebarPlanState
  /** null = leave the pin alone */
  setPinned: boolean | null
  persist: boolean
}

export function reduceSidebarPlan(state: SidebarPlanState, event: SidebarPlanEvent): SidebarPlanResult {
  if (event.type === 'plan-enter') {
    if (!event.pinned || state.autoCollapsed) return { state, setPinned: null, persist: true }
    return { state: { autoCollapsed: true }, setPinned: false, persist: false }
  }
  if (event.type === 'plan-leave') {
    if (!state.autoCollapsed) return { state, setPinned: null, persist: true }
    return { state: { autoCollapsed: false }, setPinned: true, persist: true }
  }
  if (event.planView && state.autoCollapsed) {
    return { state: { autoCollapsed: false }, setPinned: null, persist: true }
  }
  return { state, setPinned: null, persist: true }
}
