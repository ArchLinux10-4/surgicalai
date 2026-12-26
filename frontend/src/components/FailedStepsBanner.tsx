import { failedStepsNotice } from '../lib/failedSteps'
import type { SmartResult } from '../types'

export function FailedStepsBanner({ result }: { result: SmartResult | null }) {
  const notice = failedStepsNotice(result)
  if (!notice) return null
  return (
    <div className="mb-2 px-3 py-2 rounded-lg bg-danger/10 border border-danger/30 text-[12px] text-ink/90" role="alert">
      <strong className="text-danger">Not proposed:</strong> {notice.missing}.{' '}
      {notice.proposed ? <>Proposed below: {notice.proposed}.</> : 'Nothing is proposed.'}
    </div>
  )
}
