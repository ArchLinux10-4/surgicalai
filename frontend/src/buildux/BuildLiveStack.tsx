import { cardsVisible } from './buildReducer.ts'
import { BuildFileCard } from './BuildFileCard.tsx'
import { ShimmerText } from './ShimmerText.tsx'
import { useBuildRun } from './useBuildRun.ts'
import { isTerminalStatus } from './types.ts'
import './build.css'

export function BuildLiveStack({ sessionId, isStreaming = false }: { sessionId: string | null; isStreaming?: boolean }) {
  const run = useBuildRun(sessionId)
  if (!run?.visible) return null
  const cards = run.cards.filter((card) => cardsVisible(run, card))
  // The sticky header owns supervisor progress, even during final review.
  const showLine = !run.fileProgress && (run.kind === 'plan' || run.hasBuildSteps) && !isTerminalStatus(run.status)
  if (cards.length === 0 && !showLine) return null
  const line = run.thinking ? 'Thinking' : (run.detail || (isStreaming ? 'Working' : 'Working'))
  return (
    <div className="bld mx-3 pb-1">
      {cards.map((card) => <BuildFileCard key={card.id} card={card} />)}
      {showLine ? <ShimmerText text={line} /> : null}
    </div>
  )
}
