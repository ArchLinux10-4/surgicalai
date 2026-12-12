import { useEffect, useRef } from 'react'
import { isPlanViewActive, reduceSidebarPlan, type SidebarPlanState } from '../../lib/planView'
import { useAppStore } from '../../stores/appStore'

/** Collapse the sidebar while a plan tab is open, and restore it on the way out. */
export function usePlanModeSidebar() {
  const planView = useAppStore((s) => isPlanViewActive({
    browserOpen: s.browserOpen,
    hosted: !!s.settings?.is_hosted,
    planTabs: s.planTabs,
  }))
  const pinned = useAppStore((s) => s.sidebarPinned)
  const mem = useRef<SidebarPlanState>({ autoCollapsed: false })
  const prevPlan = useRef(planView)
  const expectedPin = useRef<boolean | null>(null)

  useEffect(() => {
    if (prevPlan.current === planView) return
    prevPlan.current = planView
    const result = reduceSidebarPlan(
      mem.current,
      planView
        ? { type: 'plan-enter', pinned: useAppStore.getState().sidebarPinned }
        : { type: 'plan-leave' },
    )
    mem.current = result.state
    if (result.setPinned !== null) {
      expectedPin.current = result.setPinned
      useAppStore.getState().setSidebarPinned(result.setPinned, { persist: result.persist })
    }
  }, [planView])

  useEffect(() => {
    if (expectedPin.current !== null) {
      const planned = expectedPin.current
      expectedPin.current = null
      if (pinned === planned) return
    }
    const viewing = isPlanViewActive({
      browserOpen: useAppStore.getState().browserOpen,
      hosted: !!useAppStore.getState().settings?.is_hosted,
      planTabs: useAppStore.getState().planTabs,
    })
    mem.current = reduceSidebarPlan(mem.current, { type: 'user-pin-change', planView: viewing }).state
  }, [pinned])
}
