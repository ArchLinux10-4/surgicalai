/** Attach to a background plan build and refresh UI on build events. */

import { api } from '../api/client'
import { toast } from './toast'
import { useAppStore } from '../stores/appStore'

let attachInFlight: string | null = null

export function handleBuildEvent(sessionId: string, event: any) {
  if (!event || typeof event !== 'object') return
  if (event.type === 'build_message') {
    api.chat.getMessages(sessionId).then((saved: any[]) => {
      if (useAppStore.getState().activeSessions === sessionId && saved?.length) {
        useAppStore.getState().setMessages(saved)
      }
    }).catch(() => {})
    api.sessionFiles.list(sessionId).then((files) => {
      if (useAppStore.getState().activeSessions === sessionId) {
        useAppStore.getState().setSessionFiles(files)
      }
    }).catch(() => {})
    try { window.dispatchEvent(new CustomEvent('sai-applied-refresh')) } catch { /* noop */ }
    return
  }
  if (event.type === 'build_paused') {
    toast.error(
      'Credits ran out',
      'Add Anthropic credits and press Build to continue.',
    )
  }
}

export function attachPlanBuild(sessionId: string, runId: string) {
  if (!sessionId || !runId) return
  const key = `${sessionId}:${runId}`
  if (attachInFlight === key) return
  attachInFlight = key

  const applyPlanEvent = useAppStore.getState().applyPlanEvent
  const controller = api.stream.attachBuild(
    sessionId,
    runId,
    (event) => {
      applyPlanEvent(event)
      handleBuildEvent(sessionId, event)
    },
    () => { if (attachInFlight === key) attachInFlight = null },
    () => {
      if (attachInFlight === key) attachInFlight = null
      api.chat.getActivePlan(sessionId).then((p) => {
        if (useAppStore.getState().activeSessions !== sessionId) return
        if (p?.run_id && p.tasks?.length) {
          useAppStore.getState().setPlanRunId(p.run_id)
          useAppStore.getState().setPlanTasks(p.tasks)
          useAppStore.getState().setPlanPhase((p.phase as any) || 'ready')
        }
      }).catch(() => {})
    },
  )
  return controller
}
