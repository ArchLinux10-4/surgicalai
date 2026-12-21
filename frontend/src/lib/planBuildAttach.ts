/** Attach to a background plan build and refresh UI on build events. */

import { api } from '../api/client'
import { toast } from './toast'
import { sliceFromPayload } from './planSlices'
import { buildCoverage } from './buildCoverage'
import { buildPauseNotice } from './buildPause'
import { useAppStore } from '../stores/appStore'

const attachInFlight = new Set<string>()

export function handleBuildEvent(sessionId: string, event: any) {
  if (!event || typeof event !== 'object') return
  if (event.type === 'plan_coverage') {
    const { complete, message } = buildCoverage(event)
    const state = useAppStore.getState()
    if (complete) state.clearPlanBuildError(sessionId)
    else state.setPlanBuildError(sessionId, `Build incomplete · ${message}`)
    return
  }
  if (event.type === 'plan_failed') {
    useAppStore.getState().setPlanBuildError(sessionId, String(event.reason || event.content || 'Build failed'))
    return
  }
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
    const notice = buildPauseNotice(event)
    if (notice.kind === 'question') toast.info(notice.toastTitle, notice.toastBody)
    else toast.error(notice.toastTitle, notice.toastBody)
  }
}

if (typeof window !== 'undefined') {
  window.addEventListener('sai-build-message', ((e: CustomEvent<{ sessionId?: string }>) => {
    const sid = e.detail?.sessionId
    if (sid) handleBuildEvent(sid, { type: 'build_message' })
  }) as EventListener)
}

export function attachPlanBuild(sessionId: string, runId: string) {
  if (!sessionId || !runId) return
  const key = `${sessionId}:${runId}`
  if (attachInFlight.has(key)) return
  attachInFlight.add(key)

  const controller = api.stream.attachBuild(
    sessionId,
    runId,
    (event) => {
      if (event?.type === 'tool_activity') {
        useAppStore.getState().applyToolActivity(sessionId, event)
        return
      }
      useAppStore.getState().applyPlanEvent(sessionId, event)
      handleBuildEvent(sessionId, event)
    },
    () => { attachInFlight.delete(key) },
    () => {
      attachInFlight.delete(key)
      api.chat.getActivePlan(sessionId).then((p) => {
        if (!p) return
        useAppStore.getState().setPlanSlice(sessionId, sliceFromPayload(sessionId, p))
      }).catch(() => {})
    },
  )
  return controller
}
