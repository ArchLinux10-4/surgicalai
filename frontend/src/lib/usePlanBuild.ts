import { isConfirmedOutcome } from './buildPause'
import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { toast } from './toast'
import { handleBuildEvent } from './planBuildAttach'
import { canStartBuild } from './planBuildGate'
import { BUILD_STOP_REQUESTED, buildCoverage } from './buildCoverage'
import { continueNote, continueTarget } from './planContinueTarget'
import { useAppStore } from '../stores/appStore'
import { allowCloudRun, isLargeLocalModel } from './offlineMode'

const buildControllers = new Map<string, AbortController>()
const folderLookups = new Set<string>()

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
  const repositories = useAppStore((s) => s.repositories)
  const activeRepositoryId = useAppStore(
    (s) => (s.sessions as any[]).find((x) => x.id === s.activeSessions)?.repository_id || null,
  )
  const folder = slice?.folder
  const target = continueTarget(folder, activeRepositoryId, repositories)
  const continueHint = orphaned ? continueNote(target) : ''

  // A chat deleted while its plan was open never learned the plan's folder.
  // Ask the server once; the deleted chat's folder was saved on the plan.
  useEffect(() => {
    if (!orphaned || !planId || !sid || folder !== undefined || folderLookups.has(planId)) return
    folderLookups.add(planId)
    api.chat.getPlan(planId).then((doc) => {
      const cur = useAppStore.getState().plansBySession[sid]
      if (!cur || cur.folder !== undefined) return
      useAppStore.getState().setPlanSlice(sid, {
        ...cur,
        folder: doc.repository_id
          ? { id: doc.repository_id, name: doc.repository_name || '', available: !!doc.repository_available }
          : null,
      })
    }).catch(() => { folderLookups.delete(planId) })
  }, [orphaned, planId, sid, folder])

  const busy = !!sid && (buildControllers.has(sid) || planPhase === 'implementing')
  const planBuildError = useAppStore((s) => (sid ? (s.planBuildErrorBySession[sid] || '') : ''))

  const stop = async () => {
    if (!planRunId || !sid) return
    const controller = buildControllers.get(sid)
    useAppStore.getState().setSteerPaused(sid, true)
    // A background supervisor outlives its SSE reader. Keep observing its
    // final coverage, including any writes that preceded the stop request.
    setPlanBuildError(sid, BUILD_STOP_REQUESTED)
    try {
      await api.stream.stopBuild(planRunId)
    } catch {
      if (controller === buildControllers.get(sid) && useAppStore.getState().plansBySession[sid]?.phase === 'implementing') {
        setPlanBuildError(sid, 'Stop not confirmed. Check the active build and try again.')
      }
    }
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
    // A large local model builds on this machine, so there is nothing to confirm.
    const { settings, availableModels } = useAppStore.getState()
    if (!isLargeLocalModel(settings, availableModels) && !allowCloudRun(settings, 'Build')) return
    clearPlanBuildError(sid)
    const runId = gate.runId
    const turnStarted = Date.now()
    let receivedOutcome = false
    const onPlan = (event: any) => {
      if (buildControllers.get(sid) !== controller || (event.run_id && event.run_id !== runId)) return
      if (isConfirmedOutcome(event)) receivedOutcome = true
      applyPlanEvent(sid, event)
      handleBuildEvent(sid, event)
      if (event?.type === 'plan_coverage') {
        const { complete, message } = buildCoverage(event)
        if (!complete) {
          toast.warning('Build incomplete', message)
          return
        }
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
        if (buildControllers.get(sid) !== controller) return
        buildControllers.delete(sid)
        if (!receivedOutcome) setPlanBuildError(sid, 'Build ended without confirmed coverage. Reopen the plan to check its status.')
        handleBuildEvent(sid, { type: 'build_message' })
      },
      (err) => {
        if (buildControllers.get(sid) !== controller) return
        buildControllers.delete(sid)
        const msg = typeof err === 'string' ? err : String(err)
        setPlanBuildError(sid, msg)
        toast.error('Implement failed', msg)
      },
      onPlan,
      () => handleBuildEvent(sid, { type: 'build_message' }),
      (ev) => { useAppStore.getState().applyToolActivity(sid, ev) },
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
    if (target.kind === 'folder_unavailable') {
      toast.error('Could not continue', continueNote(target))
      return
    }
    setContinuing(true)
    try {
      const moved = await api.chat.continuePlan(
        planId,
        target.kind === 'active_chat_folder' ? target.repositoryId : undefined,
      )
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
    continueHint, continueBlocked: target.kind === 'folder_unavailable',
    planBuildError, orphaned, missingFiles: slice?.missingFiles || [],
    planTitle, planPhase, planTasks, planMarkdown: slice?.markdown || '',
    chatTitle: slice?.chatTitle || '',
    planVersion: slice?.version ?? null,
    planStatus: slice?.status ?? null,
    lastUpdate: slice?.lastUpdate ?? null,
    lastUpdateAt: slice?.lastUpdateAt ?? null,
  }
}
