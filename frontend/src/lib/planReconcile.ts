import { api } from '../api/client'
import { useAppStore } from '../stores/appStore'
import { planMatchesServer, sliceFromPayload } from './planSlices'

/**
 * After a Plan turn changed the plan, read it back from the server. If the
 * screen differs, the server copy wins and replaces it, keeping the change note.
 * Never runs while a build owns the slice.
 */
export async function reconcilePlanAfterTurn(sessionId: string): Promise<'in_sync' | 'repaired' | 'skipped'> {
  const before = useAppStore.getState().plansBySession[sessionId]
  if (!before || before.phase === 'implementing') return 'skipped'
  try {
    const server = await api.chat.getActivePlan(sessionId)
    const now = useAppStore.getState().plansBySession[sessionId]
    if (!now || now.phase === 'implementing') return 'skipped'
    if (planMatchesServer(now, server)) return 'in_sync'
    const fresh = sliceFromPayload(sessionId, server)
    useAppStore.getState().setPlanSlice(sessionId, {
      ...fresh,
      orphaned: now.orphaned,
      chatTitle: now.chatTitle || fresh.chatTitle,
      lastUpdate: now.lastUpdate,
      lastUpdateAt: now.lastUpdateAt,
    })
    return 'repaired'
  } catch {
    return 'skipped'
  }
}
