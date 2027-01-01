import { useEffect, useState } from 'react'
import { canAlwaysAllowLocal } from '../lib/localAllow'
import { ApprovalFrame, approveButtonClass, secondaryButtonClass } from './ApprovalFrame'

const PILLS: Record<string, { label: string; className: string }> = {
  read: { label: 'Read', className: 'bg-success/15 text-success' },
  change: { label: 'Change', className: 'bg-accent/15 text-accent' },
  network: { label: 'Network', className: 'bg-[#ff9900]/15 text-[#ff9900]' },
  delete: { label: 'Delete', className: 'bg-danger/15 text-danger' },
  protected: { label: 'Protected', className: 'bg-danger/15 text-danger' },
  access: { label: 'Access', className: 'bg-accent/15 text-accent' },
  admin: { label: 'Admin', className: 'bg-danger/15 text-danger' },
}

export function LocalLevelPill({ level }: { level?: string }) {
  const pill = level ? PILLS[level] : undefined
  if (!pill) return null
  return (
    <span className={`inline-flex shrink-0 items-center rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${pill.className}`}>
      {pill.label}
    </span>
  )
}

export function LocalApprovalCard({
  command, level, title, summary, cwd, allowAlwaysOffered = true, editable = true,
  approveLabel = 'Allow once', skippable = false, onDecide,
}: {
  command: string
  level?: string
  title?: string
  summary?: string
  cwd?: string
  /** False for offline replies, which never save an "always allow" rule. */
  allowAlwaysOffered?: boolean
  /** False for file access, where there is no command to change. */
  editable?: boolean
  approveLabel?: string
  /** Skip leaves this step out and lets the reply carry on. */
  skippable?: boolean
  onDecide: (action: 'approve' | 'reject' | 'edit' | 'skip', command: string, always?: boolean) => void
}) {
  const [draft, setDraft] = useState(command)
  useEffect(() => { setDraft(command) }, [command])
  const changed = draft.trim() !== command.trim()
  const allowAlways = allowAlwaysOffered && canAlwaysAllowLocal(level, command) && !changed
  const danger = level === 'delete' || level === 'protected' || level === 'admin'
  return (
    <ApprovalFrame source="This Mac" danger={danger}>
    <div className="flex flex-wrap items-center gap-2">
      <LocalLevelPill level={level} />
      {title && (
        <span className="shrink-0 max-w-[18rem] truncate text-[10px] font-semibold uppercase tracking-wide text-[#ff9900]">
          {title}
        </span>
      )}
      {cwd && <span className="w-full truncate font-mono text-[10px] text-[#9aa4ae]">{cwd}</span>}
      <input
        className="min-w-[12rem] flex-1 rounded border border-white/20 bg-black/50 px-2 py-1.5 font-mono text-[12px] text-[#d6d6d6] outline-none focus:border-white/30"
        value={draft}
        readOnly={!editable}
        onChange={(e) => setDraft(e.target.value)}
        aria-label="Local command to approve"
      />
      {summary && (
        <pre className="w-full max-h-[40vh] overflow-auto whitespace-pre-wrap font-mono text-[11px] text-[#c8c8c8]">{summary}</pre>
      )}
      <button
        type="button"
        className={approveButtonClass(danger)}
        disabled={!draft.trim()}
        onClick={() => onDecide(changed ? 'edit' : 'approve', changed ? draft.trim() : command)}
      >
        {changed ? 'Run edit' : approveLabel}
      </button>
      {allowAlways && (
        <button
          type="button"
          className={secondaryButtonClass}
          onClick={() => onDecide('approve', command, true)}
        >
          Always allow
        </button>
      )}
      {skippable && (
        <button type="button" className={secondaryButtonClass} onClick={() => onDecide('skip', command)}>
          Skip
        </button>
      )}
      <button
        type="button"
        className={secondaryButtonClass}
        onClick={() => onDecide('reject', command)}
      >
        Reject
      </button>
    </div>
    </ApprovalFrame>
  )
}
