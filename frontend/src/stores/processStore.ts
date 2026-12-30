import { create } from 'zustand'
import { api } from '../api/client'
import {
  applyProcessUpdate,
  type AgentProcessRow,
} from '../lib/processes'
import { publishProcessEvent, subscribeProcessEvents } from '../lib/processEvents'

type ApprovalSlot = {
  sessionId: string
  command: string
  level: string
  title: string
  summary: string
  cwd: string
  allowAlways?: boolean
  reply: (resp: { action: string; command?: string; always?: boolean }) => void
}

type State = {
  bySession: Record<string, AgentProcessRow[]>
  approval: ApprovalSlot | null
  refresh: (sessionId: string) => Promise<void>
  stop: (id: string) => Promise<void>
  clear: (id: string) => Promise<void>
  setApproval: (slot: ApprovalSlot | null) => void
}

export const useProcessStore = create<State>((set, get) => ({
  bySession: {},
  approval: null,
  async refresh(sessionId) {
    if (!sessionId) return
    try {
      const data = await api.processes.list(sessionId)
      set(s => ({ bySession: { ...s.bySession, [sessionId]: data.processes || [] } }))
    } catch {
      /* local-only */
    }
  },
  async stop(id) {
    await api.processes.stop(id)
  },
  async clear(id) {
    await api.processes.clear(id)
  },
  setApproval(slot) {
    set({ approval: slot })
  },
}))

subscribeProcessEvents((ev) => {
  const st = useProcessStore.getState()
  if (ev.kind === 'approval') {
    st.setApproval({
      sessionId: ev.sessionId,
      command: ev.command,
      level: ev.level,
      title: ev.title,
      summary: ev.summary,
      cwd: ev.cwd,
      allowAlways: ev.allowAlways,
      reply: ev.reply,
    })
    return
  }
  const sid = ev.sessionId
  if (!sid) return
  const rows = st.bySession[sid] || []
  useProcessStore.setState({
    bySession: {
      ...st.bySession,
      [sid]: applyProcessUpdate(rows, ev.payload),
    },
  })
})