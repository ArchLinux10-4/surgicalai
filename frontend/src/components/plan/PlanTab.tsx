import { PlanCard } from './PlanCard'
import { BuildRunHeader } from '../../buildux'
import { useAppStore } from '../../stores/appStore'

export function PlanTab({ planId }: { planId: string | null }) {
  const meta = useAppStore((s) => (planId ? s.planMeta[planId] : undefined))
  const sessionId = meta?.sessionId || null
  return (
    <div className="flex flex-col min-h-full">
      {sessionId && !meta?.orphaned ? <BuildRunHeader sessionId={sessionId} /> : null}
      <div className="flex-1 overflow-y-auto py-2">
        <PlanCard sessionId={sessionId} defaultDocOpen />
      </div>
    </div>
  )
}
