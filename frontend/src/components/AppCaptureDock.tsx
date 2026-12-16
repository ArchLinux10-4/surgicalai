import { useState } from 'react'
import { useAppStore } from '../stores/appStore'
import { useAppCaptureStore } from '../stores/appCaptureStore'
import { captureAppViewportJpegB64 } from '../lib/captureAppViewport'
import { ApprovalFrame, approveButtonClass, secondaryButtonClass } from './ApprovalFrame'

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

  return (
    <div data-app-capture-dock="1">
      <ApprovalFrame source="Screenshot">
        <div className="flex flex-wrap items-center gap-2 text-[12px]">
          <span className="min-w-0 flex-1 text-[#e6e6e6]">
            Allow agent to {slot.summary || 'screenshot SurgicalAI'}?
          </span>
          <button type="button" className={approveButtonClass()} disabled={busy} onClick={() => void decide('approve')}>
            {busy ? 'Capturing…' : 'Allow'}
          </button>
          <button type="button" className={secondaryButtonClass} disabled={busy} onClick={() => void decide('reject')}>
            Reject
          </button>
        </div>
      </ApprovalFrame>
    </div>
  )
}
