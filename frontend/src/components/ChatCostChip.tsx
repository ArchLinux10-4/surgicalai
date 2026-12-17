import React, { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { formatUsd, unpricedLabel, type SessionCost } from '../lib/chatCost'

interface Props {
  sessionId: string
  refreshKey: number
  pollWhileActive?: boolean
}

export function ChatCostChip({ sessionId, refreshKey, pollWhileActive }: Props) {
  const [open, setOpen] = useState(false)
  const [cost, setCost] = useState<SessionCost | null>(null)
  const [err, setErr] = useState('')
  const delaysRef = useRef<number[]>([])

  const load = () => {
    if (!sessionId) return
    void api.chat.getCost(sessionId).then(setCost).catch((e: unknown) => {
      setErr(e instanceof Error ? e.message : 'Failed to load cost')
    })
  }

  useEffect(() => {
    load()
    return () => delaysRef.current.forEach(clearTimeout)
  }, [sessionId, refreshKey])

  useEffect(() => {
    if (!pollWhileActive || !sessionId) return
    const id = window.setInterval(load, 15000)
    return () => clearInterval(id)
  }, [pollWhileActive, sessionId])

  useEffect(() => {
    if (!sessionId) return
    delaysRef.current = [600, 3000, 8000].map(ms =>
      window.setTimeout(load, ms),
    )
    return () => delaysRef.current.forEach(clearTimeout)
  }, [refreshKey, sessionId])

  if (!sessionId) return null
  const label = cost
    ? cost.only_free && cost.calls > 0
      ? 'Free (local)'
      : formatUsd(cost.total_usd, cost.estimated)
    : err
      ? '—'
      : '…'

  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setOpen(v => !v)}
        className="text-[11px] font-mono text-muted/70 hover:text-accent bg-overlay/40 hover:bg-overlay px-1.5 py-0.5 rounded transition-colors leading-none"
        title="Estimated list-price spend for this chat"
      >
        {label}
      </button>
      {open && cost && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div className={`absolute right-0 top-full mt-1 z-50 w-[320px] max-h-[360px] overflow-y-auto rounded-lg border border-border bg-base shadow-lg p-3 text-xs ${
            cost.by_purpose.some(p => p.purpose === 'prompt_engineer')
              ? 'max-[769px]:fixed max-[769px]:inset-x-3 max-[769px]:top-auto max-[769px]:bottom-16 max-[769px]:mx-auto max-[769px]:w-auto max-[769px]:max-w-[320px] max-[769px]:max-h-[70dvh]' : ''
          }`}>
            <p className="font-medium text-fg mb-2">Chat cost (estimate)</p>
            {cost.tracking_started_at ? (
              <p className="text-muted text-[10px] mb-2">Tracked since {cost.tracking_started_at.slice(0, 10)}</p>
            ) : null}
            <p className="text-lg font-mono mb-3">{formatUsd(cost.total_usd, cost.estimated)}</p>
            <table className="w-full text-[10px] mb-3">
              <thead>
                <tr className="text-muted text-left">
                  <th className="pb-1">Model</th>
                  <th className="pb-1 text-right">Cost</th>
                </tr>
              </thead>
              <tbody>
                {cost.by_model.map(row => (
                  <tr key={`${row.provider}:${row.model}`} className="border-t border-border/50">
                    <td className="py-1 pr-2 truncate" title={row.model}>{row.model}</td>
                    <td className="py-1 text-right font-mono">{formatUsd(row.cost_usd, row.estimated)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="text-muted uppercase text-[9px] tracking-wide mb-1">By activity</p>
            <ul className="space-y-0.5 mb-2">
              {cost.by_purpose.map(p => (
                <li key={p.purpose} className="flex justify-between text-[10px]">
                  <span>{p.purpose === 'prompt_engineer' ? 'Prompt Engineer' : p.purpose}
                    {p.purpose === 'prompt_engineer' && p.input_tokens != null && p.output_tokens != null && (
                      <span className="block text-muted">{p.estimated ? 'Estimated ' : ''}tokens: {p.input_tokens.toLocaleString()} in · {p.output_tokens.toLocaleString()} out</span>
                    )}
                  </span>
                  <span className="font-mono">{formatUsd(p.cost_usd, p.purpose === 'prompt_engineer' && !!p.estimated)}</span>
                </li>
              ))}
            </ul>
            <p className="text-[10px] text-muted leading-snug">
              List-price estimate, not an invoice. ~ means usage is estimated; interrupted calls may be incomplete.
              {cost.unpriced_calls > 0 ? ` ${unpricedLabel(cost.unpriced_calls)}.` : ''}
            </p>
          </div>
        </>
      )}
    </div>
  )
}