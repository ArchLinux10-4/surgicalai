import { create } from 'zustand'
import { useAppStore } from '../stores/appStore.ts'
import { reduceRuns, type RunEvent } from './buildReducer.ts'
import { isBuildUxEnabled } from './flag.ts'
import type { BuildRun } from './types.ts'

interface BuildState {
  runs: Record<string, BuildRun | null>
  apply: (event: RunEvent) => void
  dismiss: (sessionId: string) => void
}

export const useBuildStore = create<BuildState>((set) => ({
  runs: {},
  apply: (event) => {
    const fresh: string[] = []
    set((state) => {
      const runs = reduceRuns(state.runs, event)
      if (event.sessionId && isBuildUxEnabled()) {
        const before = new Set((state.runs[event.sessionId]?.cards || []).map((card) => card.id))
        for (const card of runs[event.sessionId]?.cards || []) {
          if (!before.has(card.id)) fresh.push(card.id)
        }
      }
      return { runs }
    })
    if (event.sessionId && isBuildUxEnabled()) {
      for (const id of fresh) useAppStore.getState().appendTimelineBuild(event.sessionId, id)
    }
  },
  dismiss: (sessionId) => set((state) => ({
    runs: reduceRuns(state.runs, { type: 'dismiss', sessionId, now: Date.now() }),
  })),
}))
