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

export function usePlanBuild(sessionId?: string | null) {
  const sid = sessionId || ''
  const slice = useAppStore((s) => (sid ? s.plansBySession[sid] : undefined))
  const planRunId = slice?.runId || null
  const planTasks = slice?.tasks || []
  const planPhase = slice?.phase || 'idle'
  const planTitle = slice?.title || 'Plan'
  const planId = slice?.planId || null
  const orphaned = !!slice?.orphaned
  const applyPlanEvent = useAppStore((s) => s.applyPlanEvent)
  const addMessage = useAppStore((s) => s.addMessage)
  const setPlanBuildError = useAppStore((s) => s.setPlanBuildError)
  const clearPlanBuildError = useAppStore((s) => s.clearPlanBuildError)
  const [downloading, setDownloading] = useState(false)
  const [continuing, setContinuing] = useState(false)

  const busy = !!sid && (buildControllers.has(sid) || planPhase === 'implementing')
  const planBuildError = useAppStore((s) => (sid ? (s.planBuildErrorBySession[sid] || '') : ''))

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
      orphaned,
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
      applyPlanEvent(sid, event)
      handleBuildEvent(sid, event)
      if (event?.type === 'plan_coverage') {
        const state = useAppStore.getState()
        const viewing = !!planId && state.planTabs.activeId === planId
        const here = state.activeSessions === sid
        toast.success('Build complete', viewing && here ? 'Review the changes beside the plan' : (planTitle || 'Plan'))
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
    if ((!sid && !planId) || downloading) return
    setDownloading(true)
    try {
      const safe = (planTitle || 'plan').replace(/[^\w\- ]+/g, '_').slice(0, 80)
      await api.chat.exportPlan(sid, `${safe || 'plan'}.md`, planId || undefined)
    } catch (e: any) {
      toast.error('Download failed', String(e?.message || e))
    } finally {
      setDownloading(false)
    }
  }

  const continueInNewChat = async () => {
    if (!planId || continuing) return
    setContinuing(true)
    try {
      const moved = await api.chat.continuePlan(planId)
      const state = useAppStore.getState()
      state.rekeyPlanSlice(sid, moved.session_id)
      const sessions = await api.chat.getSessions()
      useAppStore.getState().setSessions(sessions)
      useAppStore.getState().setActiveSession(moved.session_id)
      toast.success('Plan moved', 'Attach the files this plan edits, then Build.')
    } catch (e: any) {
      toast.error('Could not continue', String(e?.message || e))
    } finally {
      setContinuing(false)
    }
  }

  return {
    busy, downloading, continuing, build, stop, download, continueInNewChat,
    planBuildError, orphaned, missingFiles: slice?.missingFiles || [],
    planTitle, planPhase, planTasks, planMarkdown: slice?.markdown || '',
    chatTitle: slice?.chatTitle || '',
    planVersion: slice?.version ?? null,
    planStatus: slice?.status ?? null,
    lastUpdate: slice?.lastUpdate ?? null,
    lastUpdateAt: slice?.lastUpdateAt ?? null,
  }
}
