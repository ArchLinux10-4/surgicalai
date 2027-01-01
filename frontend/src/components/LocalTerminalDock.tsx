import { useEffect, useRef, useState } from 'react'
import { useAppStore } from '../stores/appStore'
import { LocalApprovalCard, LocalLevelPill } from './LocalApprovalCard'
import { DockResizeHandle, useCommandDockHeight } from './DockResizeHandle'

export function LocalTerminalDock({ compact = false }: { compact?: boolean }) {
  const activeSessions = useAppStore(s => s.activeSessions)
  const lines = useAppStore(s => s.localTerminalLines)
  const localApproval = useAppStore(s => s.localApproval)
  const setLocalApproval = useAppStore(s => s.setLocalApproval)
  const visible = lines.filter(l => !activeSessions || l.sessionId === activeSessions)
  const approval = localApproval && (!activeSessions || localApproval.sessionId === activeSessions)
    ? localApproval
    : null
  const [open, setOpen] = useState(true)
  const latest = visible[visible.length - 1]
  const bodyRef = useRef<HTMLDivElement>(null)
  const size = useCommandDockHeight(compact)

  useEffect(() => {
    if (approval || visible.length) setOpen(true)
  }, [approval, visible.length])

  if (!approval && !latest) return null

  return (
    <div className="border-t border-white/10 bg-[#0c1014]">
      {open && latest && (
        <DockResizeHandle
          targetRef={bodyRef}
          targetId="local-dock-output"
          height={size.height}
          max={size.max}
          compact={compact}
          label="Resize This Mac command output"
          onResize={size.setHeight}
          onReset={size.reset}
        />
      )}
      <button
        type="button"
        className="flex w-full items-center gap-2 px-3 py-1 text-left text-[11px] text-[#9aa4ae]"
        onClick={() => setOpen(v => !v)}
      >
        <span>{open ? '▾' : '▸'}</span>
        <span className="font-semibold text-[#e6edf3]">This Mac</span>
        {latest && <LocalLevelPill level={latest.level} />}
        {latest && (
          <span className="truncate font-mono text-[11px] text-[#d6d6d6]">
            {latest.command} {latest.exit_code === 0 ? '' : `(exit ${latest.exit_code})`}
          </span>
        )}
      </button>
      {open && latest && (
        <div ref={bodyRef} id="local-dock-output" style={size.style} className="min-h-0 overflow-auto">
          <pre className="px-3 pb-2 font-mono text-[11px] text-[#c8c8c8] whitespace-pre-wrap">
            {(latest.stdout || latest.stderr || '').slice(0, 32000)}
          </pre>
        </div>
      )}
      {approval && (
        <LocalApprovalCard
          command={approval.command}
          level={approval.level}
          title={approval.title}
          summary={approval.summary}
          cwd={approval.cwd}
          allowAlwaysOffered={approval.allowAlways}
          editable={approval.allowEdit !== false}
          approveLabel={approval.level === 'access' || approval.action === 'access' ? 'Allow access' : 'Allow once'}
          skippable
          onDecide={(action, command, always) => {
            approval.reply({ action, command, always })
            setLocalApproval(null)
          }}
        />
      )}
    </div>
  )
}
