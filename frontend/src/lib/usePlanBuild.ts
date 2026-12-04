import { useState } from 'react'
import { api } from '../api/client'
import { toast } from './toast'
import { handleBuildEvent } from './planBuildAttach'
import { useAppStore } from '../stores/appStore'

let buildInFlight = false
let buildController: AbortController | null = null

export function usePlanBuild() {
  const planRunId = useAppStore((s) => s.planRunId)
  const planTitle = useAppStore((s) => s.planTitle)
  const activeSessions = useAppStore((s) => s.activeSessions)
  const applyPlanEvent = useAppStore((s) => s.applyPlanEvent)
  const addMessage = useAppStore((s) => s.addMessage)
  const [busy, setBusy] = useState(false)
  const [downloading, setDownloading] = useState(false)

  const stop = async () => {
    if (!planRunId) return
    try {
      await api.stream.stopBuild(planRunId)
    } catch { /* still abort local stream */ }
    buildController?.abort()
    buildController = null
    buildInFlight = false
    setBusy(false)
  }

  const build = () => {
    if (!activeSessions || !planRunId || busy || buildInFlight) return
    buildInFlight = true
    setBusy(true)
    const turnStarted = Date.now()
    const sid = activeSessions
    const onPlan = (event: any) => {
      applyPlanEvent(event)
      handleBuildEvent(sid, event)
    }
    buildController = api.stream.implementPlan(
      sid,
      planRunId,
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
        buildInFlight = false
        buildController = null
        setBusy(false)
        handleBuildEvent(sid, { type: 'build_message' })
      },
      (err) => {
        buildInFlight = false
        buildController = null
        setBusy(false)
        toast.error('Implement failed', err)
      },
      onPlan,
      () => handleBuildEvent(sid, { type: 'build_message' }),
    )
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

  return { busy, downloading, build, stop, download }
}