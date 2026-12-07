import { PlanCard } from './PlanCard'
import { BuildRunHeader } from '../../buildux'

export function PlanTab({ sessionId }: { sessionId: string | null }) {
  return (
    <div className="flex flex-col min-h-full">
      {sessionId ? <BuildRunHeader sessionId={sessionId} /> : null}
      <div className="flex-1 overflow-y-auto py-2">
        <PlanCard defaultDocOpen />
      </div>
    </div>
  )
}