import { useState } from 'react'
import { api } from '../api/client'
import { toast } from './toast'
import { handleBuildEvent } from './planBuildAttach'
import { canStartBuild } from './planBuildGate'
import { useAppStore } from '../stores/appStore'

const buildControllers = new Map<string, AbortController>()

export function buildInFlightSessions(): ReadonlySet<string> {
  return new Set(buildControllers.keys())
}

export function usePlanBuild() {
  const planRunId = useAppStore((s) => s.planRunId)
  const planTasks = useAppStore((s) => s.planTasks)
  const planPhase = useAppStore((s) => s.planPhase)
  const planTitle = useAppStore((s) => s.planTitle)
  const activeSessions = useAppStore((s) => s.activeSessions)
  const applyPlanEvent = useAppStore((s) => s.applyPlanEvent)
  const addMessage = useAppStore((s) => s.addMessage)
  const setPlanBuildError = useAppStore((s) => s.setPlanBuildError)
  const clearPlanBuildError = useAppStore((s) => s.clearPlanBuildError)
  const [downloading, setDownloading] = useState(false)

  const sid = activeSessions || ''
  const busy = !!sid && (buildControllers.has(sid) || planPhase === 'implementing')
  const planBuildError = sid ? (useAppStore.getState().planBuildErrorBySession[sid] || '') : ''

  const stop = async () => {
    if (!planRunId || !sid) return
    try {
      await api.stream.stopBuild(planRunId)
    } catch { /* still abort local stream */ }
    buildControllers.get(sid)?.abort()
    buildControllers.delete(sid)
  }

  const build = () => {
    const gate = canStartBuild({
      sessionId: sid || null,
      runId: planRunId,
      tasks: planTasks,
      phase: planPhase,
      inFlightSessions: buildInFlightSessions(),
    })
    if (!gate.ok) {
      toast.info(gate.reason)
      if (sid) setPlanBuildError(sid, gate.reason)
      return
    }
    if (!sid) return
    clearPlanBuildError(sid)
    const runId = gate.runId
    const turnStarted = Date.now()
    const onPlan = (event: any) => {
      applyPlanEvent(event)
      handleBuildEvent(sid, event)
      if (event?.type === 'plan_coverage') {
        toast.success('Build complete', 'Review your changes in chat')
        useAppStore.getState().setPlanTabOpen(false)
      }
    }
    const controller = api.stream.implementPlan(
      sid,
      runId,
      () => {},
      (result) => {
        addMessage({
          id: `${Date.now()}_plan_impl`,
          session_id: sid,
          role: 'assistant',
          content: '',
          created_at: new Date().toISOString(),
          _turn_ms: Date.now() - turnStarted,
          message_type: 'natural_result',
          surgical_data: JSON.stringify(result),
        } as any)
      },
      () => {
        buildControllers.delete(sid)
        handleBuildEvent(sid, { type: 'build_message' })
      },
      (err) => {
        buildControllers.delete(sid)
        const msg = typeof err === 'string' ? err : String(err)
        setPlanBuildError(sid, msg)
        toast.error('Implement failed', msg)
      },
      onPlan,
      () => handleBuildEvent(sid, { type: 'build_message' }),
    )
    buildControllers.set(sid, controller)
  }

  const download = async () => {
    if (!activeSessions || downloading) return
    setDownloading(true)
    try {
      const safe = (planTitle || 'plan').replace(/[^\w\- ]+/g, '_').slice(0, 80)
      await api.chat.exportPlan(activeSessions, `${safe || 'plan'}.md`)
    } catch (e: any) {
      toast.error('Download failed', String(e?.message || e))
    } finally {
      setDownloading(false)
    }
  }

  return { busy, downloading, build, stop, download, planBuildError }
}