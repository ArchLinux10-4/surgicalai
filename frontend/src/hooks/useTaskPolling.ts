import { useEffect } from 'react'
import { api } from '../api/client'
import { useAppStore } from '../stores/appStore'
import type { AgentTask, AgentTaskStatus } from '../types'

const TERMINAL: AgentTaskStatus[] = ['done', 'blocked', 'cancelled', 'error']
const POLL_MS = 2500

/**
 * Keeps the agentic task list in sync with Claude's actual progress.
 *
 * The live SSE stream is the *instant* channel (task_start / task_progress /
 * task_done). This hook is the *reconciliation* channel: while a run is active
 * it polls the DB-backed task state every few seconds and merges it into the
 * store. That way the UI stays correct even if the stream drops (mobile sleep,
 * proxy timeout) — the backend writes every transition to the DB as Claude
 * completes each task, so polling guarantees eventual consistency.
 *
 * Polling stops automatically once every task reaches a terminal state or the
 * run id clears, so there is no idle network chatter outside an active run.
 */
export function useTaskPolling(sessionId: string | null | undefined) {
  const taskRunId = useAppStore((s) => s.taskRunId)
  const agentTasks = useAppStore((s) => s.agentTasks)
  const setAgentTasks = useAppStore((s) => s.setAgentTasks)

  // Whether anything is still in flight (drives whether we keep polling).
  const hasActive = agentTasks.length > 0 && agentTasks.some((t) => !TERMINAL.includes(t.status))

  useEffect(() => {
    if (!sessionId || !taskRunId) return
    // Nothing left to watch — don't start a poll loop.
    if (agentTasks.length > 0 && !hasActive) return

    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | null = null

    const reconcile = (rows: any[], snapshot: AgentTask[]) => {
      if (!Array.isArray(rows) || rows.length === 0) return
      const agentRows = rows.filter((r) => (r.source || '') !== 'plan')
      if (agentRows.length === 0) return
      // Read at response time: an SSE update may have arrived while this poll was in flight.
      const current = useAppStore.getState()
      if (current.taskRunId !== taskRunId) return
      const before = new Map(snapshot.map(t => [t.id, t.progress]))
      const live = new Map(current.agentTasks.map(t => [t.id, t]))
      const merged: AgentTask[] = agentRows
        .slice()
        .sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))
        .map((r) => ({
          id: r.id,
          seq: r.seq,
          title: r.title,
          detail: r.detail,
          status: r.status as AgentTaskStatus,
          qa_score: r.qa_score ?? null,
          verdict: r.verdict ?? null,
          run_id: r.run_id,
          // Only prefer a line received during this request. A subsequent poll
          // must be able to advance progress if the stream has disconnected.
          progress: before.get(r.id) !== live.get(r.id)?.progress
            ? live.get(r.id)?.progress : r.result_summary || live.get(r.id)?.progress,
          // Prefer whichever thinking trail is longer: the live streamed copy
          // (client path) or the persisted DB copy (server-runner path).
          thinking: (() => {
            const streamed = live.get(r.id)?.thinking || ''
            const stored = (r.thinking as string) || ''
            return (streamed.length >= stored.length ? streamed : stored) || undefined
          })(),
        }))
      setAgentTasks(merged)
    }

    // Read the store at decision time so we stop promptly once everything is
    // terminal, rather than relying on the snapshot from the effect closure.
    const allTerminal = () => {
      const cur = useAppStore.getState().agentTasks
      return cur.length > 0 && cur.every((t) => TERMINAL.includes(t.status))
    }

    const tick = async () => {
      try {
        const snapshot = useAppStore.getState().agentTasks
        const rows = await api.tasks.list(sessionId, taskRunId)
        if (!cancelled) reconcile(rows as any[], snapshot)
      } catch {
        // Transient failure — keep polling; the next tick may succeed.
      }
      if (!cancelled && !allTerminal()) timer = setTimeout(tick, POLL_MS)
    }

    timer = setTimeout(tick, POLL_MS)
    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
    }
  }, [sessionId, taskRunId, hasActive, agentTasks.length, setAgentTasks])
}
