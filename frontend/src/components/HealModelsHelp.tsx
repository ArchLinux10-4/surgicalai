import { useId, useState } from 'react'
import { HelpOutline } from '@mui/icons-material'
import { HEAL_MODEL_ROWS } from '../lib/healModelHelp'

const code = 'font-mono text-[11px] text-ink'

/**
 * "?" next to Automatic fix rounds. Hover or focus it to see which model runs
 * each step of the review and fix loop. Same pattern as the image model help.
 * The popover is positioned against the nearest `relative` parent, so the
 * caller wraps the label and this icon in one `relative` element.
 */
export function HealModelsHelp() {
  const [open, setOpen] = useState(false)
  const tipId = useId()

  return (
    <span
      className="inline-flex shrink-0"
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onFocus={() => setOpen(true)}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOpen(false)
      }}
    >
      <button
        type="button"
        aria-label="Which model runs each step of the review and fix loop?"
        aria-describedby={open ? tipId : undefined}
        className="rounded p-0.5 text-muted hover:text-ink focus:outline-none focus-visible:ring-1 focus-visible:ring-accent/40"
      >
        <HelpOutline sx={{ fontSize: 15 }} />
      </button>
      {open && (
        <div
          id={tipId}
          role="tooltip"
          className="absolute left-0 top-full z-[100] w-[min(36rem,86vw)] pt-1"
        >
          <div className="rounded-lg border border-border bg-surface p-3 text-left normal-case tracking-normal shadow-lg">
            <p className="text-xs font-semibold text-ink">Models in the review and fix loop</p>
            <p className="mb-2 mt-0.5 text-[11px] leading-snug text-muted">
              Each job always uses the model shown, whichever chat model you pick.
            </p>
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-[11px]">
                <thead>
                  <tr className="text-[10px] uppercase tracking-wide text-faint">
                    <th className="pb-1.5 pr-3 font-medium">Job</th>
                    <th className="pb-1.5 pr-3 font-medium">Model</th>
                    <th className="pb-1.5 font-medium">Role</th>
                  </tr>
                </thead>
                <tbody>
                  {HEAL_MODEL_ROWS.map((row) => (
                    <tr key={row.role} className="border-t border-border/50">
                      <td className="py-1.5 pr-3 align-top leading-snug">
                        <div className="font-medium text-ink">{row.job}</div>
                        <div className="text-muted">{row.detail}</div>
                      </td>
                      <td className="whitespace-nowrap py-1.5 pr-3 align-top leading-snug">
                        <div className={code}>{row.model}</div>
                        {row.then && <div className="text-muted">then <span className={code}>{row.then}</span></div>}
                      </td>
                      <td className="whitespace-nowrap py-1.5 align-top">
                        <span className="font-mono text-[11px] text-muted">{row.role}</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </span>
  )
}
