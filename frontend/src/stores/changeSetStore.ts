import { create } from 'zustand'
import { api } from '../api/client'
import { clientLog } from '../lib/clientLog'
import { summarizeChangeSet, type ChangeSnapshot } from '../lib/changeSet'

type State = { bySession: Record<string, ChangeSnapshot | undefined> }

export const useChangeSetStore = create<State>(() => ({ bySession: {} }))

const inFlight = new Map<string, Promise<void>>()
const again = new Set<string>()
const logged = new Map<string, string>()

/** Read the server's view. A request made while one is running reads once more afterwards. */
export function loadChangeSet(sessionId: string): Promise<void> {
  if (!sessionId) return Promise.resolve()
  const running = inFlight.get(sessionId)
  if (running) {
    again.add(sessionId)
    return running
  }
  const job = (async () => {
    do {
      again.delete(sessionId)
      try {
        const snapshot = await api.changes.get(sessionId)
        useChangeSetStore.setState(s => ({ bySession: { ...s.bySession, [sessionId]: snapshot } }))
        const sum = summarizeChangeSet(snapshot)
        const counts = `${sum.ready.length}/${sum.blocked.length}/${sum.leftOut.length}/${sum.unsaved.length}`
        if (logged.get(sessionId) !== counts) {
          logged.set(sessionId, counts)
          clientLog('change_bar_state', {
            ready: sum.ready.length, blocked: sum.blocked.length,
            left_out: sum.leftOut.length, unsaved: sum.unsaved.length,
          }, sessionId)
        }
      } catch (err: any) {
        clientLog('change_bar_load_failed', { error: String(err?.message || err).slice(0, 200) }, sessionId)
      }
    } while (again.has(sessionId))
  })().finally(() => inFlight.delete(sessionId))
  inFlight.set(sessionId, job)
  return job
}
