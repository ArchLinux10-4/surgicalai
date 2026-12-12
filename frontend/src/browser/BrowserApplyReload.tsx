import { useEffect, useRef } from 'react'
import { browserApi } from './browserClient'
import { coalesceReload, reloadDelayMs } from '../lib/projectPreview'
import { useBrowserStore } from './browserStore'
import { useAppStore } from '../stores/appStore'
import { useProjectPreviewStore } from '../stores/projectPreviewStore'

/** Reloads the live page after an edit is applied, even if the tab is hidden.

When the page is the project preview, wait briefly so the dev server's file
watcher can invalidate its cache. Otherwise reload immediately, as before.
*/
export function BrowserApplyReload() {
  const timer = useRef<number | null>(null)
  const pending = useRef(false)

  useEffect(() => {
    const reload = () => {
      pending.current = false
      timer.current = null
      const latest = useBrowserStore.getState()
      if (!latest.sessionUsed || !latest.reloadAfterApply) return
      if (latest.viewMode === 'preview' && latest.frameable) {
        latest.bumpPreviewFrame()
        return
      }
      browserApi.reload().catch(() => {})
    }
    const onApplied = () => {
      const state = useBrowserStore.getState()
      if (!state.sessionUsed || !state.reloadAfterApply) return
      const sessionId = useAppStore.getState().activeSessions
      const preview = sessionId ? useProjectPreviewStore.getState().bySession[sessionId] : undefined
      const previewUrl = preview?.state === 'running' ? preview.url : ''
      const delay = reloadDelayMs(state.displayUrl, previewUrl)
      const decision = coalesceReload(pending.current, delay)
      if (!decision.fire) return
      if (delay <= 0) {
        reload()
        return
      }
      pending.current = true
      timer.current = window.setTimeout(reload, delay)
    }
    window.addEventListener('sai-applied-refresh', onApplied)
    return () => {
      window.removeEventListener('sai-applied-refresh', onApplied)
      if (timer.current != null) window.clearTimeout(timer.current)
      pending.current = false
    }
  }, [])
  return null
}
