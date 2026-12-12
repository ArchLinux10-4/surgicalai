/** Open plan tabs. At most five, keyed by plan id, independent of the chat. */

export const MAX_OPEN_PLAN_TABS = 5

export interface PlanTabState {
  ids: string[]
  activeId: string | null
}

export type OpenPlanResult = 'opened' | 'activated' | 'full'

const EMPTY: PlanTabState = { ids: [], activeId: null }

export function openPlan(
  state: PlanTabState,
  id: string,
  opts?: { activate?: boolean },
): { state: PlanTabState; result: OpenPlanResult } {
  const activate = opts?.activate !== false
  if (!id) return { state, result: 'full' }
  if (state.ids.includes(id)) {
    if (!activate || state.activeId === id) return { state, result: 'activated' }
    return { state: { ids: state.ids, activeId: id }, result: 'activated' }
  }
  if (state.ids.length >= MAX_OPEN_PLAN_TABS) return { state, result: 'full' }
  return {
    state: {
      ids: [...state.ids, id],
      activeId: activate ? id : state.activeId,
    },
    result: 'opened',
  }
}

export function closePlan(state: PlanTabState, id: string): PlanTabState {
  const idx = state.ids.indexOf(id)
  if (idx < 0) return state
  const ids = state.ids.filter((item) => item !== id)
  if (state.activeId !== id) return { ids, activeId: state.activeId }
  const activeId = ids[idx] ?? ids[idx - 1] ?? null
  return { ids, activeId }
}

export function sanitize(state: PlanTabState, validIds: Iterable<string>): PlanTabState {
  const valid = new Set(validIds)
  const ids = state.ids.filter((id) => valid.has(id)).slice(0, MAX_OPEN_PLAN_TABS)
  const activeId = state.activeId && ids.includes(state.activeId) ? state.activeId : null
  return { ids, activeId }
}

export function serialize(state: PlanTabState): string {
  return JSON.stringify({
    ids: state.ids.slice(0, MAX_OPEN_PLAN_TABS),
    activeId: state.activeId,
  })
}

export function parsePlanTabs(raw: string | null | undefined): PlanTabState {
  if (!raw) return { ...EMPTY, ids: [] }
  try {
    const data = JSON.parse(raw)
    if (!data || typeof data !== 'object') return { ids: [], activeId: null }
    const seen = new Set<string>()
    const ids: string[] = []
    const incoming = Array.isArray(data.ids) ? data.ids : []
    for (const item of incoming) {
      if (typeof item !== 'string' || !item || seen.has(item)) continue
      seen.add(item)
      ids.push(item)
      if (ids.length >= MAX_OPEN_PLAN_TABS) break
    }
    const activeId = typeof data.activeId === 'string' && ids.includes(data.activeId)
      ? data.activeId
      : null
    return { ids, activeId }
  } catch {
    return { ids: [], activeId: null }
  }
}
