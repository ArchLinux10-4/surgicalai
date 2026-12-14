/** Open a plan tab from a search row or a markdown link. */

import { api } from '../api/client'
import { sliceFromPayload } from './planSlices'
import { toast } from './toast'
import { useAppStore } from '../stores/appStore'

/** Switch the open chat to the plan's session so the agent pane matches the document. */
export async function focusPlanSession(planId: string): Promise<void> {
  const meta = useAppStore.getState().planMeta[planId]
  if (!meta?.sessionId || meta.orphaned) return
  if (useAppStore.getState().activeSessions === meta.sessionId) return
  useAppStore.getState().setActiveSession(meta.sessionId)
  try {
    const msgs = await api.chat.getMessages(meta.sessionId)
    if (useAppStore.getState().activeSessions === meta.sessionId) {
      useAppStore.getState().setMessages(msgs)
    }
  } catch {
    if (useAppStore.getState().activeSessions === meta.sessionId) {
      useAppStore.getState().setMessages([])
    }
  }
}

export async function openPlanById(planId: string): Promise<boolean> {
  let doc
  try {
    doc = await api.chat.getPlan(planId)
  } catch {
    toast.error('Plan not found')
    return false
  }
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
  const result = useAppStore.getState().openPlanTab(doc.plan_id)
  if (result === 'full') {
    toast.info('Close a plan tab first (5 max)')
    return false
  }
  await focusPlanSession(doc.plan_id)
  if (doc.phase === 'implementing' && doc.run_id) {
    const { attachPlanBuild } = await import('./planBuildAttach')
    attachPlanBuild(doc.session_id, doc.run_id)
  }
  return true
}
