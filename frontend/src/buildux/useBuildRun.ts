import { useMemo } from 'react'
import { useAppStore } from '../stores/appStore.ts'
import { isBuildUxEnabled } from './flag.ts'
import { withServerTasks } from './buildReducer.ts'
import { useBuildStore } from './buildStore.ts'
import type { BuildRun } from './types.ts'

/** The run for this session. Server-runner mode reads the polled task list. */
export function useBuildRun(sessionId: string | null | undefined): BuildRun | null {
  const run = useBuildStore((state) => (sessionId ? state.runs[sessionId] ?? null : null))
  const agentTasks = useAppStore((state) => state.agentTasks)
  const active = useAppStore((state) => state.activeSessions)
  return useMemo(() => {
    if (!sessionId || !run || !isBuildUxEnabled()) return null
    if (run.serverRun && active === sessionId) return withServerTasks(run, agentTasks)
    return run
  }, [sessionId, run, agentTasks, active])
}
