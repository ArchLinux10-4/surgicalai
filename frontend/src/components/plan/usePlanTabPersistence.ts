import { useEffect, useRef } from 'react'
import { api } from '../../api/client'
import { sliceFromPayload } from '../../lib/planSlices'
import { parsePlanTabs, sanitize, serialize } from '../../lib/planTabs'
import { useAppStore } from '../../stores/appStore'
import { useAuthStore } from '../../stores/authStore'

/** Restore this user's open plan tabs, and write them back as they change. */
export function usePlanTabPersistence() {
  const userId = useAuthStore((s) => s.user?.id || '')
  const planTabs = useAppStore((s) => s.planTabs)
  const readyFor = useRef('')

  useEffect(() => {
    readyFor.current = ''
    if (!userId) {
      useAppStore.setState({
        planTabs: { ids: [], activeId: null },
        planMeta: {},
        plansBySession: {},
      })
      return
    }
    const key = `surgicalai.planTabs.v1:${userId}`
    const parsed = parsePlanTabs(localStorage.getItem(key))
    let cancelled = false
    ;(async () => {
      const valid: string[] = []
      for (const id of parsed.ids) {
        try {
          const doc = await api.chat.getPlan(id)
          if (cancelled) return
          useAppStore.getState().setPlanSlice(doc.session_id, sliceFromPayload(doc.session_id, {
            plan_id: doc.plan_id,
            run_id: doc.run_id,
            phase: doc.phase,
            tasks: doc.tasks,
            markdown: doc.markdown,
            title: doc.title,
            version: doc.version,
            orphaned: doc.orphaned,
            chat_title: doc.chat_title,
            missing_files: doc.missing_files,
            repository_id: doc.repository_id,
            repository_name: doc.repository_name,
            repository_available: doc.repository_available,
          }))
          valid.push(id)
        } catch {
          /* plan was removed or belongs to someone else */
        }
      }
      if (cancelled) return
      const kept = sanitize({ ids: parsed.ids, activeId: null }, valid)
      useAppStore.setState({ planTabs: { ids: kept.ids, activeId: null } })
      readyFor.current = userId
    })()
    return () => { cancelled = true }
  }, [userId])

  useEffect(() => {
    if (!userId || readyFor.current !== userId) return
    try {
      localStorage.setItem(`surgicalai.planTabs.v1:${userId}`, serialize(planTabs))
    } catch { /* private mode */ }
  }, [userId, planTabs])
}
