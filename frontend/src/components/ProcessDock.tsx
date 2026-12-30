import { useAppStore } from '../stores/appStore'
import { useProcessStore } from '../stores/processStore'
import { LocalApprovalCard } from './LocalApprovalCard'

export function ProcessDock() {
  const activeSessions = useAppStore(s => s.activeSessions)
  const approval = useProcessStore(s => s.approval)
  const setApproval = useProcessStore(s => s.setApproval)
  const slot = approval && (!activeSessions || approval.sessionId === activeSessions) ? approval : null
  if (!slot) return null
  return (
    <LocalApprovalCard
      command={slot.command}
      level={slot.level === 'input' ? 'change' : slot.level}
      title={slot.title || 'Process'}
      summary={slot.summary}
      cwd={slot.cwd}
      allowAlwaysOffered={slot.allowAlways}
      onDecide={(action, command, always) => {
        slot.reply({ action, command, always })
        setApproval(null)
      }}
    />
  )
}