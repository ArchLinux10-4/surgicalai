import { create } from 'zustand'
import { api } from '../api/client'
import { chipPollDelayMs, type ProjectPreviewStatus } from '../lib/projectPreview'
import { createStatusPoller } from '../lib/statusPoller'

type Scope = 'file' | 'session'

interface ProjectPreviewStore {
  bySession: Record<string, ProjectPreviewStatus>
  setStatus: (sessionId: string, status: ProjectPreviewStatus, scope?: Scope) => void
}

export const useProjectPreviewStore = create<ProjectPreviewStore>((set) => ({
  bySession: {},
  setStatus: (sessionId, status, scope = 'file') => set((state) => {
    const prev = state.bySession[sessionId]
    const next = scope === 'session' && prev
      ? { ...status, disk_state: status.disk_state ?? prev.disk_state }
      : status
    return { bySession: { ...state.bySession, [sessionId]: next } }
  }),
}))

export function selectProjectPreview(
  bySession: Record<string, ProjectPreviewStatus>,
  sessionId: string | null,
): ProjectPreviewStatus | null {
  if (!sessionId) return null
  return bySession[sessionId] ?? null
}

const poller = createStatusPoller<ProjectPreviewStatus>({
  fetchStatus: (sessionId) => api.previewProject.status(sessionId),
  onStatus: (sessionId, status) => {
    useProjectPreviewStore.getState().setStatus(sessionId, status, 'session')
  },
  delayMs: (status) => chipPollDelayMs(status.state),
})

/** One poller per session, shared by the card, the chip, and the Browser banner. */
export function watchProjectPreview(sessionId: string): () => void {
  return poller.watch(sessionId)
}

/** Call after start, stop, or restart so polling resumes if it had gone quiet while idle. */
export function pokeProjectPreview(sessionId: string): void {
  poller.poke(sessionId)
}
