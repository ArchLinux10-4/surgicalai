import { create } from 'zustand'

type Progress = {
  phase: 'idle' | 'syncing' | 'deferred' | 'error' | 'done'
  total: number
  completed: number
  updated: number
}
const idle: Progress = { phase: 'idle', total: 0, completed: 0, updated: 0 }
const progress = create<{ sessionId: string | null; value: Progress }>(() => ({ sessionId: null, value: idle }))

export function useFolderSyncState(sessionId: string | null) {
  return progress(s => s.sessionId === sessionId ? s.value : idle)
}

export function reportFolderSync(sessionId: string, value: Progress = idle) {
  progress.setState({ sessionId, value })
  if (value.phase === 'done') window.setTimeout(() => {
    if (progress.getState().value === value) progress.setState({ value: idle })
  }, 6000)
}

export function retryFolderSync() {
  window.dispatchEvent(new Event('sai-refresh-folder'))
}
