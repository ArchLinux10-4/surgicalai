import { create } from 'zustand'
import { api } from '../api/client'
import { chipPollDelayMs, type ProjectPreviewStatus } from '../lib/projectPreview'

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

let watchSessionId = ''
let watchers = 0
let timer: ReturnType<typeof setTimeout> | null = null
let generation = 0

async function tick(gen: number) {
  const sessionId = watchSessionId
  if (!sessionId || watchers <= 0 || gen !== generation) return
  try {
    const status = await api.previewProject.status(sessionId)
    if (gen !== generation || watchSessionId !== sessionId) return
    useProjectPreviewStore.getState().setStatus(sessionId, status, 'session')
    const delay = chipPollDelayMs(status.state)
    if (delay == null || watchers <= 0 || gen !== generation) return
    timer = setTimeout(() => { void tick(gen) }, delay)
  } catch {
    if (gen !== generation || watchers <= 0) return
    timer = setTimeout(() => { void tick(gen) }, 5000)
  }
}

/** One poller per session, shared by the card, the chip, and the Browser banner. */
export function watchProjectPreview(sessionId: string): () => void {
  if (!sessionId) return () => {}
  if (watchSessionId !== sessionId) {
    generation += 1
    watchSessionId = sessionId
    if (timer) clearTimeout(timer)
    timer = null
    watchers = 0
  }
  watchers += 1
  const gen = generation
  if (watchers === 1) void tick(gen)
  let released = false
  return () => {
    if (released || generation !== gen) return
    released = true
    watchers = Math.max(0, watchers - 1)
    if (watchers === 0) {
      generation += 1
      if (timer) clearTimeout(timer)
      timer = null
    }
  }
}
