/** Pub/sub for screenshot_app approval stream events. */

export type AppCaptureApprovalEvent = {
  kind: 'approval'
  sessionId: string
  summary: string
  reply: (resp: {
    action: 'approve' | 'reject'
    image_jpeg_b64?: string
  }) => void
}

type Listener = (ev: AppCaptureApprovalEvent) => void

const listeners = new Set<Listener>()

export function subscribeAppCaptureEvents(listener: Listener): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function publishAppCaptureEvent(event: AppCaptureApprovalEvent): void {
  for (const fn of listeners) fn(event)
}
