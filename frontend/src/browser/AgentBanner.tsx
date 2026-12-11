import { useEffect, useState } from 'react'
import { browserAgentApi } from './agentApi'

/** One row under the address bar: lets the user turn agent control of this browser on or off. */
export function AgentBanner() {
  const [enabled, setEnabled] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let cancelled = false
    browserAgentApi.settings()
      .then((s) => { if (!cancelled) setEnabled(!!s.enabled) })
      .catch(() => { if (!cancelled) setEnabled(null) })   // hosted returns 404: hide the row
    return () => { cancelled = true }
  }, [])

  if (enabled === null) return null

  const toggle = async () => {
    if (busy) return
    setBusy(true)
    try {
      const next = await browserAgentApi.save({ enabled: !enabled })
      setEnabled(!!next.enabled)
    } catch { /* keep the old value */ }
    setBusy(false)
  }

  return (
    <div className="flex items-center gap-2 border-b border-border bg-surface/90 px-3 py-1 text-[11px] text-muted">
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={enabled} disabled={busy} onChange={toggle} />
        <span className="font-semibold text-ink">Let the agent control this browser</span>
      </label>
      {enabled && <span>Reading is automatic. Actions on other sites ask you first.</span>}
    </div>
  )
}
