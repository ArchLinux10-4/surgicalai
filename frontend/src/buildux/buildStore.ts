import { create } from 'zustand'
import { reduceRuns, type RunEvent } from './buildReducer.ts'
import type { BuildRun } from './types.ts'

interface BuildState {
  runs: Record<string, BuildRun | null>
  apply: (event: RunEvent) => void
  dismiss: (sessionId: string) => void
}

export const useBuildStore = create<BuildState>((set) => ({
  runs: {},
  apply: (event) => set((state) => ({ runs: reduceRuns(state.runs, event) })),
  dismiss: (sessionId) => set((state) => ({
    runs: reduceRuns(state.runs, { type: 'dismiss', sessionId, now: Date.now() }),
  })),
}))
