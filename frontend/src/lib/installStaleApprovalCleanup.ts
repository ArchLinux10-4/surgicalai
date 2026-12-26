import { useAppStore } from '../stores/appStore'
import { useProcessStore } from '../stores/processStore'
import { useBrowserAgentStore } from '../browser/agentStore'
import { useAppCaptureStore } from '../stores/appCaptureStore'
import { useChangeApprovalStore } from '../stores/changeApprovalStore'
import { keepUnlessStopped, sessionsThatStopped } from './staleApprovals'

let installed = false

/** Clears approval cards whose run has ended. Safe to call more than once. */
export function installStaleApprovalCleanup(): void {
  if (installed) return
  installed = true
  useAppStore.subscribe((state, prev) => {
    if (state.streamingSessions === prev.streamingSessions) return
    const stopped = sessionsThatStopped(prev.streamingSessions, state.streamingSessions)
    if (!stopped.length) return
    const patch: Partial<typeof state> = {}
    if (keepUnlessStopped(state.awsApproval, stopped) !== state.awsApproval) patch.awsApproval = null
    if (keepUnlessStopped(state.gitApproval, stopped) !== state.gitApproval) patch.gitApproval = null
    if (keepUnlessStopped(state.localApproval, stopped) !== state.localApproval) patch.localApproval = null
    if (keepUnlessStopped(state.mcpApproval, stopped) !== state.mcpApproval) patch.mcpApproval = null
    if (Object.keys(patch).length) useAppStore.setState(patch)
    const proc = useProcessStore.getState()
    if (keepUnlessStopped(proc.approval, stopped) !== proc.approval) proc.setApproval(null)
    const browser = useBrowserAgentStore.getState()
    if (keepUnlessStopped(browser.approval, stopped) !== browser.approval) browser.setApproval(null)
    const capture = useAppCaptureStore.getState()
    if (keepUnlessStopped(capture.approval, stopped) !== capture.approval) capture.setApproval(null)
    const changes = useChangeApprovalStore.getState()
    if (keepUnlessStopped(changes.approval, stopped) !== changes.approval) changes.setApproval(null)
  })
}
