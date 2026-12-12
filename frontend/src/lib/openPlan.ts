/** Open a plan tab from a search row or a markdown link. */

import { api } from '../api/client'
import { sliceFromPayload } from './planSlices'
import { toast } from './toast'
import { useAppStore } from '../stores/appStore'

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
  }))
  const result = useAppStore.getState().openPlanTab(doc.plan_id)
  if (result === 'full') {
    toast.info('Close a plan tab first (5 max)')
    return false
  }
  if (doc.phase === 'implementing' && doc.run_id) {
    const { attachPlanBuild } = await import('./planBuildAttach')
    attachPlanBuild(doc.session_id, doc.run_id)
  }
  return true
}
