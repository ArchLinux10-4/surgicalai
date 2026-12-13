import { useState } from 'react'
import { useAppStore } from '../stores/appStore'
import { useAppCaptureStore } from '../stores/appCaptureStore'
import { captureAppViewportJpegB64 } from '../lib/captureAppViewport'

/**
 * Approval row for screenshot_app. Always asks; captures the SurgicalAI UI on Allow.
 */
export function AppCaptureDock() {
  const activeSessions = useAppStore(s => s.activeSessions)
  const approval = useAppCaptureStore(s => s.approval)
  const setApproval = useAppCaptureStore(s => s.setApproval)
  const [busy, setBusy] = useState(false)
  const mine = (sid: string) => !activeSessions || sid === activeSessions
  const slot = approval && mine(approval.sessionId) ? approval : null
  if (!slot) return null

  const decide = async (action: 'approve' | 'reject') => {
    if (action === 'reject') {
      slot.reply({ action: 'reject' })
      setApproval(null)
      return
    }
    setBusy(true)
    try {
      const image_jpeg_b64 = await captureAppViewportJpegB64()
      slot.reply({ action: 'approve', image_jpeg_b64 })
    } catch {
      slot.reply({ action: 'reject' })
    } finally {
      setBusy(false)
      setApproval(null)
    }
  }

  const btn = 'shrink-0 rounded border border-white/15 px-2 py-1 text-[11px] font-semibold text-ink hover:bg-white/5 disabled:opacity-50'
  return (
    <div
      data-app-capture-dock="1"
      className="flex flex-wrap items-center gap-2 border-t border-white/10 bg-[#0c1014] px-3 py-1.5 text-[11px]"
    >
      <span className="font-semibold text-ink">Screenshot</span>
      <span className="truncate text-[#d6d6d6]">
        Allow agent to {slot.summary || 'screenshot SurgicalAI'}?
      </span>
      <button type="button" className={btn} disabled={busy} onClick={() => void decide('approve')}>
        {busy ? 'Capturing…' : 'Allow'}
      </button>
      <button type="button" className={btn} disabled={busy} onClick={() => void decide('reject')}>
        Reject
      </button>
    </div>
  )
}
