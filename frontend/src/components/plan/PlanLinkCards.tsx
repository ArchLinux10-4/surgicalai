import React from 'react'
import { DescriptionOutlined } from '@mui/icons-material'
import type { PlanHit } from '../../types'
import { openPlanById } from '../../lib/openPlan'

/**
 * One "Open plan" card per plan an agent found with the plans tool. The app
 * draws these from the tool row, so they show even when the model names the
 * plan without writing its link.
 */
export const PlanLinkCards = React.memo(function PlanLinkCards({ hits }: { hits: PlanHit[] }) {
  if (!hits.length) return null
  return (
    <div className="mt-3 space-y-1.5" data-testid="plan-link-cards">
      {hits.map(hit => (
        <div
          key={hit.id}
          className="flex items-center gap-2.5 rounded-lg border border-border/50 bg-surface/40 px-2.5 py-2"
          data-testid="plan-link-card"
        >
          <DescriptionOutlined sx={{ fontSize: 16 }} className="flex-shrink-0 text-accent" aria-hidden />
          <div className="min-w-0 flex-1">
            <div className="truncate text-[13px] font-medium text-ink" title={hit.title}>{hit.title}</div>
            {hit.meta ? <div className="truncate text-[11px] text-muted">{hit.meta}</div> : null}
          </div>
          <button
            type="button"
            data-testid="open-plan-button"
            className="flex-shrink-0 text-[12px] font-semibold text-accent hover:underline"
            onClick={() => { void openPlanById(hit.id) }}
          >
            Open plan
          </button>
        </div>
      ))}
    </div>
  )
})
