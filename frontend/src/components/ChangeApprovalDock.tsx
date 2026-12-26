import { useEffect, useState } from 'react'
import { useAppStore } from '../stores/appStore'
import { useChangeApprovalStore } from '../stores/changeApprovalStore'
import { ApprovalFrame, approveButtonClass, secondaryButtonClass } from './ApprovalFrame'

/** The agent asked to apply, save or undo. Nothing is written until the user presses the button. */
export function ChangeApprovalDock() {
  const activeSessions = useAppStore(s => s.activeSessions)
  const approval = useChangeApprovalStore(s => s.approval)
  const setApproval = useChangeApprovalStore(s => s.setApproval)
  const [ticked, setTicked] = useState<Set<string>>(new Set())
  const [error, setError] = useState('')
  const slot = approval && (!activeSessions || approval.sessionId === activeSessions) ? approval : null

  useEffect(() => {
    setTicked(new Set((approval?.card.items || []).filter(i => i.checked).map(i => i.id)))
    setError('')
  }, [approval])

  if (!slot) return null
  const { card } = slot
  const verb = card.action === 'apply' ? 'Apply' : card.action === 'save' ? 'Save' : 'Undo'
  const needsTick = card.items.length > 0

  const decide = (action: 'approve' | 'reject') => {
    if (!slot.reply({ action, ids: [...ticked] })) return setError('Not sent. The connection is closed.')
    setApproval(null)
  }
  const toggle = (id: string) => setTicked(prev => {
    const next = new Set(prev)
    if (!next.delete(id)) next.add(id)
    return next
  })

  return (
    <ApprovalFrame source="Proposed changes">
      <div className="text-[12px] text-[#e6e6e6]">
        <p className="font-semibold">{card.title}</p>
        {card.note && <p className="text-[#ffad33]">{card.note}</p>}
        <div className="mt-1 max-h-[35vh] overflow-auto">
          {card.items.map(item => (
            <label key={item.id} className="flex items-start gap-2 py-0.5">
              <input type="checkbox" className="mt-0.5" checked={ticked.has(item.id)} onChange={() => toggle(item.id)} />
              <span className="min-w-0 [overflow-wrap:anywhere]">
                {item.file} · {item.label}
                <span className="text-[#a0a7b0]"> · asked: {item.request}</span>
                {item.reason && <span className="block text-[#ffad33]">{item.reason}</span>}
              </span>
            </label>
          ))}
          {card.diffs.map((d, i) => (
            <details key={`${d.file}-${i}`} className="mt-1">
              <summary className="cursor-pointer text-[#a0a7b0]">Diff: {d.file}</summary>
              <pre className="mt-1 overflow-x-auto rounded-md bg-black/40 p-2 text-[11px] leading-4 font-mono">
                {d.diff.split('\n').map((line, n) => (
                  <div key={n} className={line.startsWith('+') ? 'text-[#7ee787]' : line.startsWith('-') ? 'text-[#ff7b72]' : 'text-[#a0a7b0]'}>{line || ' '}</div>
                ))}
              </pre>
            </details>
          ))}
        </div>
        {error && <p role="alert" className="text-[#ff7b72]">{error}</p>}
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <button type="button" className={approveButtonClass()} disabled={needsTick && !ticked.size} onClick={() => decide('approve')}>
            {needsTick ? `${verb} selected (${ticked.size})` : verb}
          </button>
          <button type="button" className={secondaryButtonClass} onClick={() => decide('reject')}>Reject</button>
        </div>
      </div>
    </ApprovalFrame>
  )
}
